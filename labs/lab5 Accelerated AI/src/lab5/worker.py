from __future__ import annotations

import multiprocessing
import os
import signal
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import typer
from opentelemetry import trace
from opentelemetry.trace import SpanKind
from rich.console import Console

from lab5.config import SLA_P95_E2E_MS, load_settings
from lab5.consumer import StreamConsumer, decode, start_group_at_end
from lab5.engines import ENGINE_CHOICES, create_engine
from lab5.events import epoch_ms, map_mitre
from lab5.telemetry import (
    compute_health_level,
    extract_trace_context,
    init_telemetry,
)

app = typer.Typer(help="Run Lab 5 Accelerated AI Consumer Worker(s) against Redpanda Pandaproxy.")
console = Console()


class _RollingRate:
    def __init__(self, window_seconds: float = 5.0):
        self.window_seconds = window_seconds
        self._points: deque[tuple[float, int]] = deque()

    def add(self, count: int) -> float:
        now = time.perf_counter()
        self._points.append((now, count))
        cutoff = now - self.window_seconds
        while self._points and self._points[0][0] < cutoff:
            self._points.popleft()
        total = sum(c for _, c in self._points)
        span = max(now - self._points[0][0], 0.5) if self._points else self.window_seconds
        return total / span


def _run_single_worker(
    *,
    worker_index: int,
    engine_name: str,
    batch_size: int,
    topic: str,
    group_id: str,
    run_id: str,
    trace_sample_rate: float,
    max_events: int,
    threads: int,
    server_url: str,
    enrich_ms: float,
    n_workers: int,
    ready_count: Any,
) -> None:
    control = Path(os.environ["LAB5_CONTROL"]) if "LAB5_CONTROL" in os.environ else None
    settings = load_settings()
    worker_id = f"worker-{worker_index}"

    try:
        engine = create_engine(
            engine_name,
            settings.models_dir,
            nthread=threads,
            server_url=server_url or settings.inference_server_url,
        )
    except (RuntimeError, FileNotFoundError) as exc:
        print(f"[{worker_id}] ERROR: {exc}", flush=True)
        raise SystemExit(1) from None
    telemetry = init_telemetry(
        settings,
        service_name="lab5-ai-worker",
        sample_rate=trace_sample_rate,
        metric_export_interval_ms=2000,
    )
    consumer = StreamConsumer(settings.kafka_bootstrap, group_id, topic)

    stop_requested = False

    def _handle_signal(signum, frame):
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    proc = psutil.Process(os.getpid())
    proc.cpu_percent(interval=None)

    rate = _RollingRate(window_seconds=5.0)
    total_processed = 0
    total_anomalies = 0
    last_status_t = time.perf_counter()
    busy_accum_s = 0.0
    window_start_t = time.perf_counter()

    # The sklearn-single baseline always works 1-by-1
    effective_bsz = 1 if engine_name == "sklearn-single" else batch_size
    total_ignored = 0
    active_run_id = run_id

    def _update_gauges(eps: float) -> tuple[float, int, str]:
        nonlocal busy_accum_s, window_start_t, last_status_t
        now_t = time.perf_counter()
        lag = consumer.lag()
        util = min(100.0, busy_accum_s / max(now_t - window_start_t, 0.001) * 100.0)
        level, text = compute_health_level(util, lag)
        gauge_attrs = {"run_id": active_run_id, "engine": engine_name, "worker_id": worker_id, "topic": topic}
        telemetry.throughput_eps.set(round(eps, 2), attributes=gauge_attrs)
        telemetry.utilization_pct.set(round(util, 2), attributes=gauge_attrs)
        telemetry.cpu_pct.set(round(proc.cpu_percent(interval=None), 2), attributes=gauge_attrs)
        telemetry.consumer_lag.set(lag, attributes=gauge_attrs)
        telemetry.health_level.set(level, attributes=gauge_attrs)
        busy_accum_s = 0.0
        window_start_t = last_status_t = now_t
        return util, lag, text

    try:
        partitions = consumer.connect()
        print(
            f"[{worker_id}] READY | engine={engine_name} batch_size={effective_bsz} topic={topic} "
            f"partitions={partitions or 'none (more workers than partitions: this worker stays idle)'} run_id={run_id}",
            flush=True,
        )
        with ready_count.get_lock():
            ready_count.value += 1
            if ready_count.value == n_workers:
                print(f">>> {n_workers} worker(s) READY | run_id={run_id}", flush=True)
                if control:
                    (control / "ready").touch()

        while not stop_requested:
            if control and (control / "stop").exists():
                break
            chunk = consumer.poll_batch(effective_bsz)
            if not chunk:
                if control and (control / "drain").exists() and consumer.lag(strict=True) == 0:
                    _update_gauges(rate.add(0))
                    (control / worker_id).touch()
                    # Stay in the group until all peers finish to avoid a rebalance.
                    while not (control / "stop").exists():
                        time.sleep(0.1)
                    break
                # Keep the gauges alive while idle (utilization -> 0, lag check)
                if time.perf_counter() - last_status_t >= 2.0:
                    _update_gauges(rate.add(0))
                continue

            busy_t0 = time.perf_counter()
            recv_ms = epoch_ms()

            events_list: list[dict[str, Any]] = []
            metas: list[dict[str, Any]] = []
            for msg in chunk:
                val = decode(msg)
                meta = val.get("_meta") or {}
                if "event" not in val or (run_id != "auto" and meta.get("run_id") != run_id):
                    total_ignored += 1
                    if total_ignored == 1:
                        print(
                            f"[{worker_id}] WARNING: ignoring events tagged run_id={meta.get('run_id')!r}, "
                            f"this worker expects {run_id!r}. Check --run-id in Locust.",
                            flush=True,
                        )
                    continue
                events_list.append(val["event"])
                metas.append(meta)
            if not events_list:
                consumer.commit(chunk)
                continue

            # Respect run_id from incoming Locust message if worker used default "auto"
            msg_run_id = metas[0].get("run_id") if metas else None
            active_run_id = str(msg_run_id) if (run_id == "auto" and msg_run_id) else run_id
            active_profile = str(metas[0].get("load_profile", "manual")) if metas else "manual"

            attrs = {
                "run_id": active_run_id,
                "engine": engine_name,
                "worker_id": worker_id,
                "load_profile": active_profile,
                "topic": topic,
            }

            # Pick a parent trace context if any event in this batch carries traceparent
            parent_ctx = None
            for m in metas:
                tp = m.get("traceparent")
                if tp:
                    parent_ctx = extract_trace_context({"traceparent": tp})
                    break

            do_trace = parent_ctx is not None or telemetry.should_trace()

            if do_trace:
                with telemetry.tracer.start_as_current_span(
                    "worker.process_batch",
                    context=parent_ctx,
                    kind=SpanKind.CONSUMER,
                ) as batch_span:
                    batch_span.set_attribute("lab5.run_id", active_run_id)
                    batch_span.set_attribute("lab5.engine", engine_name)
                    batch_span.set_attribute("lab5.worker_id", worker_id)
                    batch_span.set_attribute("lab5.batch_size", len(events_list))
                    batch_span.set_attribute("lab5.load_profile", active_profile)

                    result = engine.score_batch(events_list, run_id=active_run_id)
                    _enrich(telemetry, enrich_ms, len(events_list), attrs)

                    batch_span.set_attribute("lab5.preprocess_ms", round(result.preprocess_ms, 3))
                    batch_span.set_attribute("lab5.inference_ms", round(result.inference_ms, 3))

                    done_ms = epoch_ms()
                    _record_telemetry_and_alerts(
                        telemetry=telemetry,
                        events_list=events_list,
                        metas=metas,
                        result=result,
                        recv_ms=recv_ms,
                        done_ms=done_ms,
                        attrs=attrs,
                        active_run_id=active_run_id,
                        engine_name=engine_name,
                    )
            else:
                result = engine.score_batch(events_list, run_id=active_run_id)
                _enrich(telemetry, enrich_ms, len(events_list), attrs)
                done_ms = epoch_ms()
                _record_telemetry_and_alerts(
                    telemetry=telemetry,
                    events_list=events_list,
                    metas=metas,
                    result=result,
                    recv_ms=recv_ms,
                    done_ms=done_ms,
                    attrs=attrs,
                    active_run_id=active_run_id,
                    engine_name=engine_name,
                )

            consumer.commit(chunk)
            busy_accum_s += time.perf_counter() - busy_t0
            bsz_actual = len(events_list)
            total_processed += bsz_actual
            total_anomalies += int(result.predictions.sum())
            eps = rate.add(bsz_actual)

            if time.perf_counter() - last_status_t >= 2.0:
                util, lag, health_txt = _update_gauges(eps)
                print(
                    f"[{worker_id}] run={active_run_id} | processed={total_processed} "
                    f"anomalies={total_anomalies} | eps={eps:.1f} | "
                    f"prep={result.preprocess_ms:.2f}ms inf={result.inference_ms:.2f}ms (bsz={bsz_actual}) | "
                    f"util={util:.0f}% lag={lag} [{health_txt}]",
                    flush=True,
                )

            if max_events > 0 and total_processed >= max_events:
                stop_requested = True
    finally:
        engine.close()
        consumer.close()
        telemetry.shutdown()
        print(
            f"[{worker_id}] Stopped cleanly. Total processed={total_processed}, anomalies={total_anomalies}, "
            f"ignored (other run_id)={total_ignored}",
            flush=True,
        )


def _enrich(telemetry, enrich_ms: float, n_events: int, attrs: dict[str, Any]) -> None:
    """Simulate a blocking threat-intelligence lookup (I/O wait, no CPU) that takes enrich_ms per event."""
    if enrich_ms <= 0:
        return
    t0 = time.perf_counter()
    if trace.get_current_span().is_recording():
        with telemetry.tracer.start_as_current_span("worker.threat_intel_lookup", attributes=attrs) as span:
            span.set_attribute("lab5.run_id", attrs["run_id"])
            span.set_attribute("lab5.batch_size", n_events)
            time.sleep(n_events * enrich_ms / 1000.0)
    else:
        time.sleep(n_events * enrich_ms / 1000.0)
    telemetry.enrich_ms.record((time.perf_counter() - t0) * 1000.0 / n_events, attributes=attrs)


def _record_telemetry_and_alerts(
    *,
    telemetry,
    events_list: list[dict[str, Any]],
    metas: list[dict[str, Any]],
    result,
    recv_ms: float,
    done_ms: float,
    attrs: dict[str, Any],
    active_run_id: str,
    engine_name: str,
) -> None:
    bsz = len(events_list)
    anomaly_count = int(result.predictions.sum())

    telemetry.events_processed.add(bsz, attributes=attrs)
    if anomaly_count > 0:
        telemetry.anomalies_detected.add(anomaly_count, attributes=attrs)
    telemetry.batch_size_hist.record(bsz, attributes=attrs)
    telemetry.preprocess_ms.record(result.preprocess_ms / bsz, attributes=attrs)
    telemetry.inference_ms.record(result.inference_ms / bsz, attributes=attrs)

    # Synthetic labels are only used for evaluation after inference.
    labels = [event.get("label_hint") for event in events_list]
    if all(label in (0, 1) for label in labels):
        telemetry.attacks_scored.add(sum(labels), attributes=attrs)
        tp = sum(int(pred) for label, pred in zip(labels, result.predictions) if label == 1)
        telemetry.true_positives.add(tp, attributes=attrs)

    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute("lab5.anomalies", anomaly_count)
        span.set_attribute("lab5.topic", attrs["topic"])

    # Each event has its own arrival time, even when the batch finishes together.
    max_wait = 0.0
    for ev, meta, score, pred in zip(events_list, metas, result.anomaly_scores, result.predictions):
        produced = meta.get("produced_ts_ms")
        timing = {}
        if produced is not None:
            wait = max(0.0, recv_ms - float(produced))
            latency = max(0.0, done_ms - float(produced))
            max_wait = max(max_wait, wait)
            telemetry.queue_wait_ms.record(wait, attributes=attrs)
            telemetry.e2e_latency_ms.record(latency, attributes=attrs)
            timing = {
                "lab5.queue_wait_ms": round(wait, 2),
                "lab5.e2e_latency_ms": round(latency, 2),
                "lab5.late": latency > SLA_P95_E2E_MS,
            }
        if int(pred) == 1:
            tactic, technique = map_mitre(ev, 1)
            telemetry.emit_alert_log(
                f"Security anomaly detected: {tactic} ({technique}) on {ev.get('host')} by {ev.get('user')} [score={float(score):.4f}]",
                attributes={
                    "lab5.run_id": active_run_id,
                    "lab5.engine": engine_name,
                    "event.id": str(ev.get("event_id", "")),
                    "event.type": str(ev.get("event_type", "")),
                    "user.name": str(ev.get("user", "")),
                    "host.name": str(ev.get("host", "")),
                    "source.ip": str(ev.get("source_ip", "")),
                    "geo.city": str(ev.get("city", "")),
                    "mitre.tactic": tactic,
                    "mitre.technique": technique,
                    "ml.anomaly_score": round(float(score), 5),
                    "lab5.worker_id": attrs["worker_id"],
                    "lab5.load_profile": attrs["load_profile"],
                    "lab5.topic": attrs["topic"],
                    "lab5.batch_size": bsz,
                    "lab5.label": {1: "attack", 0: "benign"}.get(ev.get("label_hint"), "unknown"),
                    **timing,
                },
            )
    if span.is_recording():
        span.set_attribute("lab5.max_queue_wait_ms", round(max_wait, 2))


@app.command()
def main(
    engine: str = typer.Option("sklearn-single", help=f"Inference engine: {', '.join(ENGINE_CHOICES)}"),
    batch_size: int = typer.Option(1, min=1, help="Micro-batch size (always 1 for sklearn-single)"),
    topic: str = typer.Option("secops.raw.1p", help="Redpanda topic (secops.raw.1p or secops.raw.4p)"),
    run_id: str = typer.Option("auto", help="Run ID. Events with another run_id are ignored ('auto' accepts all)"),
    workers: int = typer.Option(1, min=1, max=8, help="Number of parallel worker processes in the consumer group"),
    threads: int = typer.Option(0, min=0, help="Treelite CPU threads per worker (0 = auto; use 1 with 4 workers)"),
    enrich_ms: float = typer.Option(0.0, min=0.0, help="Simulated threat-intel lookup per event, ms (I/O wait)"),
    trace_sample_rate: float = typer.Option(0.10, min=0.0, max=1.0, help="Sampling of batches without a Locust trace"),
    group: str = typer.Option("", help="Consumer group name (default: a new group for every start)"),
    max_events: int = typer.Option(0, min=0, help="Stop after N events per worker (0 = run until Ctrl+C)"),
    server_url: str = typer.Option("", help="Inference server URL (for --engine remote)"),
) -> None:
    if engine not in ENGINE_CHOICES:
        console.print(f"[red]Invalid engine '{engine}'. Choose from: {', '.join(ENGINE_CHOICES)}[/red]")
        raise typer.Exit(code=1)

    settings = load_settings()
    group_id = group or f"lab5-{run_id}-{datetime.now():%H%M%S}"
    if not group:
        try:
            start_group_at_end(settings.kafka_bootstrap, group_id, topic)
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from None

    ready_count = multiprocessing.Value("i", 0)
    kwargs = {
        "engine_name": engine,
        "batch_size": batch_size,
        "topic": topic,
        "group_id": group_id,
        "run_id": run_id,
        "trace_sample_rate": trace_sample_rate,
        "max_events": max_events,
        "threads": threads,
        "server_url": server_url,
        "enrich_ms": enrich_ms,
        "n_workers": workers,
        "ready_count": ready_count,
    }
    if workers == 1:
        _run_single_worker(worker_index=1, **kwargs)
        return

    console.print(f"[bold cyan]Launching {workers} parallel workers on '{topic}'...[/bold cyan]")
    procs = [
        multiprocessing.Process(target=_run_single_worker, kwargs={"worker_index": idx, **kwargs})
        for idx in range(1, workers + 1)
    ]
    for p in procs:
        p.start()
    try:
        while any(p.is_alive() for p in procs):
            if any(p.exitcode not in (None, 0) for p in procs):
                for p in procs:
                    if p.is_alive():
                        p.terminate()
                raise typer.Exit(code=1)
            time.sleep(0.2)
        if any(p.exitcode for p in procs):
            raise typer.Exit(code=1)
    except KeyboardInterrupt:
        # Ctrl+C reaches the children too: give them time to flush telemetry and leave the group
        console.print("[yellow]Stopping workers...[/yellow]")
        for p in procs:
            p.join(timeout=15)
        for p in procs:
            if p.is_alive():
                p.terminate()


if __name__ == "__main__":
    app()

from __future__ import annotations

import multiprocessing
import os
import signal
import time
from collections import deque
from typing import Any

import psutil
import typer
from opentelemetry.trace import SpanKind
from rich.console import Console

from lab5.config import load_settings
from lab5.engines import ENGINE_CHOICES, create_engine
from lab5.events import epoch_ms, map_mitre
from lab5.pandaproxy import PandaproxyConsumer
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
    auto_offset_reset: str,
    max_events: int,
    threads: int,
    server_url: str,
) -> None:
    settings = load_settings()
    worker_id = f"worker-{worker_index}"

    engine = create_engine(
        engine_name,
        settings.models_dir,
        nthread=threads,
        server_url=server_url or settings.inference_server_url,
    )
    telemetry = init_telemetry(
        settings,
        service_name="lab5-ai-worker",
        sample_rate=trace_sample_rate,
        metric_export_interval_ms=2000,
    )
    consumer = PandaproxyConsumer(
        settings.pandaproxy_url,
        group_id=group_id,
        topic=topic,
        admin_url=settings.redpanda_admin_url,
        instance_prefix=worker_id,
        auto_offset_reset=auto_offset_reset,
    )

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

    # For sklearn-single baseline, intentionally poll smaller chunks to mirror 1-by-1 consumption
    poll_max_bytes = 4096 if (engine_name == "sklearn-single" and batch_size <= 1) else max(32_768, batch_size * 1024)

    try:
        consumer.connect()
        print(
            f"[{worker_id}] READY | engine={engine_name} batch_size={batch_size} "
            f"topic={topic} group={group_id} run_id={run_id} sample_rate={trace_sample_rate}",
            flush=True,
        )

        while not stop_requested:
            records = consumer.poll_batch(timeout_ms=100, max_bytes=poll_max_bytes)
            if not records:
                # Periodically update idle gauges (utilization -> 0, lag check)
                now_t = time.perf_counter()
                if now_t - last_status_t >= 2.0:
                    lag = consumer.estimate_lag()
                    eps = rate.add(0)
                    window_s = max(now_t - window_start_t, 0.001)
                    util = min(100.0, (busy_accum_s / window_s) * 100.0)
                    health_lvl, health_txt = compute_health_level(util, lag)
                    attrs = {"run_id": run_id, "engine": engine_name, "worker_id": worker_id, "topic": topic}
                    telemetry.throughput_eps.set(round(eps, 2), attributes=attrs)
                    telemetry.utilization_pct.set(round(util, 2), attributes=attrs)
                    telemetry.cpu_pct.set(round(proc.cpu_percent(interval=None), 2), attributes=attrs)
                    telemetry.consumer_lag.set(lag, attributes=attrs)
                    telemetry.health_level.set(health_lvl, attributes=attrs)
                    busy_accum_s = 0.0
                    window_start_t = now_t
                    last_status_t = now_t
                continue

            # Split fetched records into configured micro-batches
            effective_bsz = 1 if engine_name == "sklearn-single" else max(1, batch_size)
            for start in range(0, len(records), effective_bsz):
                chunk = records[start : start + effective_bsz]
                busy_t0 = time.perf_counter()
                recv_ms = epoch_ms()

                events_list: list[dict[str, Any]] = []
                metas: list[dict[str, Any]] = []
                for rec in chunk:
                    val = rec.get("value") or {}
                    if "event" in val:
                        events_list.append(val["event"])
                        metas.append(val.get("_meta") or {})
                    else:
                        events_list.append(val)
                        metas.append({})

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

                busy_accum_s += time.perf_counter() - busy_t0
                bsz_actual = len(events_list)
                total_processed += bsz_actual
                total_anomalies += int(result.predictions.sum())
                eps = rate.add(bsz_actual)

                now_t = time.perf_counter()
                if now_t - last_status_t >= 2.0:
                    lag = consumer.estimate_lag()
                    window_s = max(now_t - window_start_t, 0.001)
                    util = min(100.0, (busy_accum_s / window_s) * 100.0)
                    health_lvl, health_txt = compute_health_level(util, lag)

                    telemetry.throughput_eps.set(round(eps, 2), attributes=attrs)
                    telemetry.utilization_pct.set(round(util, 2), attributes=attrs)
                    telemetry.cpu_pct.set(round(proc.cpu_percent(interval=None), 2), attributes=attrs)
                    telemetry.consumer_lag.set(lag, attributes=attrs)
                    telemetry.health_level.set(health_lvl, attributes=attrs)

                    print(
                        f"[{worker_id}] run={active_run_id} | processed={total_processed} "
                        f"anomalies={total_anomalies} | eps={eps:.1f} | "
                        f"prep={result.preprocess_ms:.2f}ms inf={result.inference_ms:.2f}ms (bsz={bsz_actual}) | "
                        f"util={util:.0f}% lag={lag} [{health_txt}]",
                        flush=True,
                    )
                    busy_accum_s = 0.0
                    window_start_t = now_t
                    last_status_t = now_t

                if max_events > 0 and total_processed >= max_events:
                    stop_requested = True
                    break

            consumer.commit()
    finally:
        engine.close()
        consumer.close()
        telemetry.shutdown()
        print(
            f"[{worker_id}] Stopped cleanly. Total processed={total_processed}, anomalies={total_anomalies}",
            flush=True,
        )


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

    # Record queue wait & end-to-end latency
    queue_waits: list[float] = []
    e2e_latencies: list[float] = []
    for meta in metas:
        prod_ts = meta.get("produced_ts_ms")
        if prod_ts is not None:
            qw = max(0.0, recv_ms - float(prod_ts))
            e2e = max(0.0, done_ms - float(prod_ts))
            queue_waits.append(qw)
            e2e_latencies.append(e2e)

    if queue_waits:
        # Record batch mean + max so histograms stay lightweight even at high EPS
        avg_qw = sum(queue_waits) / len(queue_waits)
        avg_e2e = sum(e2e_latencies) / len(e2e_latencies)
        telemetry.queue_wait_ms.record(avg_qw, attributes=attrs)
        telemetry.e2e_latency_ms.record(avg_e2e, attributes=attrs)
    else:
        avg_qw = 0.0
        avg_e2e = result.preprocess_ms + result.inference_ms

    # Emit structured SIEM alert logs to ClickStack for detected anomalies
    for ev, score, pred in zip(events_list, result.anomaly_scores, result.predictions):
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
                    "lab5.queue_wait_ms": round(avg_qw, 2),
                    "lab5.e2e_latency_ms": round(avg_e2e, 2),
                },
            )


@app.command()
def main(
    engine: str = typer.Option("sklearn-single", help=f"Inference engine: {', '.join(ENGINE_CHOICES)}"),
    batch_size: int = typer.Option(1, min=1, help="Micro-batch size (ignored for sklearn-single)"),
    topic: str = typer.Option("secops.raw.1p", help="Redpanda topic (secops.raw.1p or secops.raw.4p)"),
    group: str = typer.Option("lab5-detectors", help="Consumer group name"),
    run_id: str = typer.Option("auto", help="Run ID tag ('auto' inherits run_id from Locust events)"),
    workers: int = typer.Option(1, min=1, max=8, help="Number of parallel worker processes in the consumer group"),
    trace_sample_rate: float = typer.Option(0.10, min=0.0, max=1.0, help="Fallback trace sampling rate"),
    auto_offset_reset: str = typer.Option("latest", help="Offset reset policy (latest or earliest)"),
    max_events: int = typer.Option(0, min=0, help="Stop after N events per worker (0 = run indefinitely)"),
    threads: int = typer.Option(0, min=0, help="Treelite CPU threads per worker (0 = auto; use 1-2 with 4 workers)"),
    server_url: str = typer.Option("", help="Dynamic Batching Inference Server URL (for --engine remote)"),
) -> None:
    if engine not in ENGINE_CHOICES:
        console.print(f"[red]Invalid engine '{engine}'. Choose from: {', '.join(ENGINE_CHOICES)}[/red]")
        raise typer.Exit(code=1)

    if workers == 1:
        _run_single_worker(
            worker_index=1,
            engine_name=engine,
            batch_size=batch_size,
            topic=topic,
            group_id=group,
            run_id=run_id,
            trace_sample_rate=trace_sample_rate,
            auto_offset_reset=auto_offset_reset,
            max_events=max_events,
            threads=threads,
            server_url=server_url,
        )
        return

    console.print(f"[bold cyan]Launching {workers} parallel workers in consumer group '{group}' on '{topic}'...[/bold cyan]")
    procs: list[multiprocessing.Process] = []
    for idx in range(1, workers + 1):
        p = multiprocessing.Process(
            target=_run_single_worker,
            kwargs={
                "worker_index": idx,
                "engine_name": engine,
                "batch_size": batch_size,
                "topic": topic,
                "group_id": group,
                "run_id": run_id,
                "trace_sample_rate": trace_sample_rate,
                "auto_offset_reset": auto_offset_reset,
                "max_events": max_events,
                "threads": threads,
                "server_url": server_url,
            },
        )
        p.start()
        procs.append(p)

    try:
        for p in procs:
            p.join()
    except KeyboardInterrupt:
        console.print("[yellow]Stopping workers...[/yellow]")
        for p in procs:
            p.terminate()
        for p in procs:
            p.join(timeout=5)


if __name__ == "__main__":
    app()

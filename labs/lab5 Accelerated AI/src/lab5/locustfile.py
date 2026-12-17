"""
Lab 5 Locust Load Generator -> Redpanda HTTP Proxy (Pandaproxy :8082).

Manual load - set users, run_id and topic in the Web UI (http://localhost:8089):
    uv run locust -f src/lab5/locustfile.py

Scripted load - starts by itself, Web UI stays available, exits 15 s after the end:
    uv run locust -f src/lab5/locustfile.py --shape burst --run-id exp0_baseline --autostart --autoquit 15

Shapes: normal | burst | sustained | attack_surge | step (see _SHAPE_SCHEDULES below)
"""

from __future__ import annotations

import logging
import math
import os
import time
from copy import copy

from flask import jsonify, request
from gevent.event import Event
from locust import HttpUser, LoadTestShape, constant_throughput, events, task
from opentelemetry.trace import SpanKind

from lab5.config import (
    DEFAULT_ATTACK_PERCENT, DEFAULT_TRACE_RATE, DEFAULT_USER_RPS, ENGINE_CHOICES,
    SLA_MAX_LAG, SLA_P95_E2E_MS, load_settings,
)
from lab5.events import epoch_ms, generate_event
from lab5.pandaproxy import VND_KAFKA_JSON_V2, VND_KAFKA_V2
from lab5.pipeline import Pipeline
from lab5.telemetry import TelemetryBundle, init_telemetry, inject_trace_context


_SETTINGS = load_settings()
_TELEMETRY: TelemetryBundle | None = None
_SHAPE_SCHEDULES: dict[str, list[tuple[int, int, float]]] = {
    # (end_second, target_users, spawn_rate)  -- each user sends ~5 req/s
    "normal": [(60, 5, 5.0)],                                          # ~25 EPS steady
    "burst": [(10, 5, 5.0), (25, 40, 20.0), (45, 5, 20.0)],            # 25 -> 200 -> 25 EPS
    "sustained": [(60, 50, 25.0)],                                     # ~250 EPS sustained
    "attack_surge": [(10, 5, 5.0), (40, 40, 20.0), (55, 5, 20.0)],    # burst with a longer peak; use with --produce-batch 5
    "step": [(15, 10, 10.0), (30, 25, 15.0), (45, 50, 20.0), (60, 80, 25.0)],
}

_RUN_CONFIG = {}
_PIPELINE: Pipeline | None = None
_CLOSED = Event()
log = logging.getLogger(__name__)
_TOPICS = (_SETTINGS.topic_1p, _SETTINGS.topic_4p)

# name, default, minimum, maximum, UI tooltip
_FIELDS = [
    ("requests_per_user", DEFAULT_USER_RPS, 0.01, 1000, "Target POSTs per second per user"),
    ("attack_percent", DEFAULT_ATTACK_PERCENT, 1, 99, "Compromised user weight in percent (rounded to whole users)"),
    ("produce_batch", int(os.getenv("LAB5_PRODUCE_BATCH", "1")), 1, 1000, "Events per HTTP POST"),
    ("batch_size", 1, 1, 10000, "Max events per worker batch (sklearn-single always uses 1)"),
    ("workers", 1, 1, 8, "Consumer processes in one Kafka group"),
    ("threads", 1, 0, 128, "Treelite threads per process or remote server (0 = auto)"),
    ("enrich_ms", 0.0, 0, 1000, "Simulated lookup time per event in ms"),
    ("max_batch_size", 64, 1, 10000, "Remote only: maximum server batch rows"),
    ("max_wait_ms", 15.0, 1, 10000, "Remote only: server batching window in ms"),
    ("trace_sample_rate", float(os.getenv("LAB5_TRACE_SAMPLE_RATE", str(DEFAULT_TRACE_RATE))), 0, 1, "Base trace probability"),
    ("drain_seconds", 15, 0, 600, "Time allowed to clear the queue after load stops (0 = skip)"),
]


@events.init_command_line_parser.add_listener
def _add_custom_arguments(parser):
    parser.add_argument("--run-id", default=os.getenv("LAB5_RUN_ID", "exp0_baseline"), is_required=True,
                        help=f"Unique experiment tag. Course SLA: p95 <= {SLA_P95_E2E_MS:g} ms and lag <= {SLA_MAX_LAG} events")
    parser.add_argument("--shape", choices=("manual", *_SHAPE_SCHEDULES), default=os.getenv("LAB5_SHAPE") or "manual",
                        help="Manual uses Users and Ramp up. Other profiles follow a schedule.")
    parser.add_argument("--target-topic", choices=_TOPICS, default=os.getenv("LAB5_TARGET_TOPIC", _TOPICS[0]),
                        help="Redpanda topic shared by producer and workers")
    parser.add_argument("--engine", choices=ENGINE_CHOICES, default="sklearn-single", help="ML scoring engine")
    for name, default, low, high, label in _FIELDS:
        parser.add_argument("--" + name.replace("_", "-"), type=type(default), default=default,
                            help=f"{label} ({low} to {high})")


def _validate(o):
    if not o.run_id.strip() or o.run_id == "auto" or o.run_id.startswith("-"):
        raise ValueError("Enter a unique Run Id (auto is reserved)")
    if o.shape not in ("manual", *_SHAPE_SCHEDULES) or o.engine not in ENGINE_CHOICES or o.target_topic not in _TOPICS:
        raise ValueError("Invalid shape, engine or topic")
    for name, default, low, high, _ in _FIELDS:
        value = getattr(o, name)
        if not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
    if o.shape == "manual" and (o.num_users < 1 or not math.isfinite(o.spawn_rate) or o.spawn_rate <= 0):
        raise ValueError("Users and ramp up must be positive")


@events.init.add_listener
def _init(environment, web_ui, **kwargs):
    if not web_ui:
        return

    @web_ui.app.before_request
    def validate_form():
        if request.method != "POST" or not request.path.endswith("/swarm"):
            return
        opts = environment.parsed_options
        if _PIPELINE and environment.runner.state not in ("running", "spawning"):
            return jsonify(success=False, message="Wait for pipeline startup or shutdown to finish")
        candidate = copy(opts)
        try:
            for key in ("run_id", "shape", "engine", "target_topic", *(f[0] for f in _FIELDS)):
                if key in request.form:
                    setattr(candidate, key, type(getattr(opts, key))(request.form[key]))
            candidate.num_users = int(request.form.get("user_count", 1))
            candidate.spawn_rate = float(request.form.get("spawn_rate", 1))
            _validate(candidate)
        except ValueError as exc:
            return jsonify(success=False, message=str(exc))
        if not _PIPELINE and not request.form.get("run_time"):
            opts.run_time = None


@events.test_start.add_listener
def _on_test_start(environment, **kwargs):
    global _TELEMETRY
    o = _PIPELINE.options
    _RUN_CONFIG.update(run_id=o.run_id, target_topic=o.target_topic, profile=o.shape, produce_batch=o.produce_batch)
    NormalWorkstationUser.weight = 100 - o.attack_percent
    CompromisedHostUser.weight = o.attack_percent
    BaseSecurityEndpointUser.wait_time = constant_throughput(o.requests_per_user)
    if _TELEMETRY is None:
        _TELEMETRY = init_telemetry(_SETTINGS, service_name="lab5-locust-producer", sample_rate=o.trace_sample_rate)
    else:
        _TELEMETRY.sample_rate = o.trace_sample_rate

    _TELEMETRY.otel_logger.emit(
        timestamp=time.time_ns(), event_name="lab5.run.start",
        body=f"Started {o.run_id} with {o.shape} load and {o.engine}",
        attributes={
            **{f"lab5.{key}": getattr(o, key) for key in
               ("run_id", "shape", "target_topic", "engine", *(field[0] for field in _FIELDS))},
            "lab5.sla_p95_ms": SLA_P95_E2E_MS, "lab5.sla_lag": SLA_MAX_LAG,
        },
    )


@events.test_stop.add_listener
def _stop_pipeline(environment, **kwargs):
    global _PIPELINE
    if _PIPELINE:
        try:
            _PIPELINE.close()
        finally:
            _PIPELINE = None
            _CLOSED.set()


@events.quitting.add_listener
def _on_quitting(environment, **kwargs) -> None:
    # Locust fires quitting before runner.quit() on Ctrl+C. Stop traffic first.
    if _PIPELINE:
        environment.runner.stop()
        # A concurrent UI Stop may still be draining while the runner already reports stopped.
        _CLOSED.wait()
    if _TELEMETRY is not None:
        _TELEMETRY.shutdown()


class BaseSecurityEndpointUser(HttpUser):
    """Simulates a corporate endpoint / EDR agent streaming telemetry via Pandaproxy."""

    abstract = True
    host = _SETTINGS.pandaproxy_url
    # Each simulated endpoint emits ~5 requests/sec (scale via Users count!)
    wait_time = constant_throughput(DEFAULT_USER_RPS)
    is_compromised: bool = False

    def _emit_events(self) -> None:
        topic = str(_RUN_CONFIG["target_topic"])
        run_id = str(_RUN_CONFIG["run_id"])
        profile = str(_RUN_CONFIG["profile"])
        batch_n = int(_RUN_CONFIG["produce_batch"])
        headers = {"Content-Type": VND_KAFKA_JSON_V2, "Accept": VND_KAFKA_V2}

        records = []
        now_ms = epoch_ms()

        sample_trace = _TELEMETRY is not None and _TELEMETRY.should_trace()

        if sample_trace and _TELEMETRY is not None:
            with _TELEMETRY.tracer.start_as_current_span("produce.security_event", kind=SpanKind.PRODUCER) as span:
                trace_carrier = inject_trace_context()
                for _ in range(batch_n):
                    ev = generate_event(is_anomaly=self.is_compromised)
                    records.append(
                        {
                            "key": ev["host"],
                            "value": {
                                "_meta": {
                                    "run_id": run_id,
                                    "load_profile": profile,
                                    "produced_ts_ms": now_ms,
                                    "traceparent": trace_carrier.get("traceparent", ""),
                                },
                                "event": ev,
                            },
                        }
                    )
                span.set_attribute("lab5.run_id", run_id)
                span.set_attribute("lab5.load_profile", profile)
                span.set_attribute("kafka.topic", topic)
                span.set_attribute("lab5.batch_size", batch_n)
                span.set_attribute("lab5.is_compromised_host", self.is_compromised)

                resp = self.client.post(
                    f"/topics/{topic}",
                    headers=headers,
                    json={"records": records},
                    name=f"POST /topics/{topic} ({'attack' if self.is_compromised else 'normal'})",
                )
        else:
            for _ in range(batch_n):
                ev = generate_event(is_anomaly=self.is_compromised)
                records.append(
                    {
                        "key": ev["host"],
                        "value": {
                            "_meta": {
                                "run_id": run_id,
                                "load_profile": profile,
                                "produced_ts_ms": now_ms,
                                "traceparent": "",
                            },
                            "event": ev,
                        },
                    }
                )
            resp = self.client.post(
                f"/topics/{topic}",
                headers=headers,
                json={"records": records},
                name=f"POST /topics/{topic} ({'attack' if self.is_compromised else 'normal'})",
            )

        if _TELEMETRY is not None and resp.ok:
            _TELEMETRY.events_produced.add(
                batch_n,
                attributes={"run_id": run_id, "load_profile": profile, "topic": topic},
            )


class NormalWorkstationUser(BaseSecurityEndpointUser):
    """Healthy workstation generating regular login and process events."""

    weight = 7
    is_compromised = False

    @task
    def send_normal_telemetry(self) -> None:
        self._emit_events()


class CompromisedHostUser(BaseSecurityEndpointUser):
    """Compromised host generating brute-force, encoded PowerShell, and exfil events."""

    weight = 3
    is_compromised = True

    @task
    def send_attack_telemetry(self) -> None:
        self._emit_events()


class LabWorkloadShape(LoadTestShape):
    """The first tick runs before Locust spawns any users, including in headless mode."""

    use_common_options = True

    def tick(self):
        global _PIPELINE
        env = self.runner.environment
        opts = env.parsed_options
        try:
            if _PIPELINE is None:
                _validate(opts)
                _CLOSED.clear()
                _PIPELINE = Pipeline(copy(opts))
                _PIPELINE.start()
                self.reset_time()
            _PIPELINE.check()
        except Exception as exc:
            log.exception("Pipeline failed")
            self.runner.log_exception("lab5", str(exc), "")
            env.process_exit_code = 1
            return None

        o = _PIPELINE.options
        elapsed = self.get_run_time()
        if o.run_time and elapsed >= o.run_time:
            return None
        if o.shape == "manual":
            return opts.num_users, opts.spawn_rate
        for end, users, rate in _SHAPE_SCHEDULES[o.shape]:
            if elapsed < end:
                return users, rate
        return None

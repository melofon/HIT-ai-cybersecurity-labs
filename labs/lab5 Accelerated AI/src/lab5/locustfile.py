"""
Lab 5 Locust Load Generator -> Redpanda HTTP Proxy (Pandaproxy :8082).

Manual load - set users, run_id and topic in the Web UI (http://localhost:8089):
    uv run locust -f src/lab5/locustfile.py

Scripted load - starts by itself, Web UI stays available, exits 15 s after the end:
    uv run locust -f src/lab5/locustfile.py --shape burst --run-id exp0_baseline --autostart --autoquit 15

Shapes: normal | burst | sustained | attack_surge | step (see _SHAPE_SCHEDULES below)
"""

from __future__ import annotations

import os
import random
import sys

from locust import HttpUser, LoadTestShape, constant_throughput, events, task
from opentelemetry.trace import SpanKind

from lab5.config import load_settings
from lab5.events import epoch_ms, generate_event
from lab5.pandaproxy import VND_KAFKA_JSON_V2, VND_KAFKA_V2
from lab5.telemetry import TelemetryBundle, init_telemetry, inject_trace_context



def _selected_shape() -> str:
    """Locust needs the shape while importing this file, i.e. before it parses the command line."""
    for i, arg in enumerate(sys.argv):
        if arg == "--shape" and i + 1 < len(sys.argv):
            return sys.argv[i + 1].strip().lower()
        if arg.startswith("--shape="):
            return arg.split("=", 1)[1].strip().lower()
    return os.getenv("LAB5_SHAPE", "").strip().lower()


_SELECTED_SHAPE = _selected_shape()
_SETTINGS = load_settings()
_TELEMETRY: TelemetryBundle | None = None
_RUN_CONFIG: dict[str, object] = {
    "run_id": os.getenv("LAB5_RUN_ID", "exp0_baseline"),
    "target_topic": os.getenv("LAB5_TARGET_TOPIC", _SETTINGS.topic_1p),
    "profile": _SELECTED_SHAPE or "manual",
    "trace_sample_rate": float(os.getenv("LAB5_TRACE_SAMPLE_RATE", "0.10")),
    "produce_batch": int(os.getenv("LAB5_PRODUCE_BATCH", "1")),
}


@events.init_command_line_parser.add_listener
def _add_custom_arguments(parser) -> None:
    """Custom fields appear automatically in both CLI and Locust Web UI (:8089)."""
    parser.add_argument(
        "--run-id",
        type=str,
        default=os.getenv("LAB5_RUN_ID", "exp0_baseline"),
        help="Experiment run_id tag sent to Redpanda & ClickStack",
    )
    parser.add_argument(
        "--shape",
        type=str,
        default=_SELECTED_SHAPE,
        include_in_web_ui=False,
        help="Scripted load shape: normal, burst, sustained, attack_surge, step",
    )
    parser.add_argument(
        "--target-topic",
        type=str,
        default=os.getenv("LAB5_TARGET_TOPIC", _SETTINGS.topic_1p),
        help="Target Redpanda topic (secops.raw.1p or secops.raw.4p)",
    )
    parser.add_argument(
        "--trace-sample-rate",
        type=float,
        default=float(os.getenv("LAB5_TRACE_SAMPLE_RATE", "0.10")),
        help="Fraction of produced events that start a distributed trace (0.0 - 1.0)",
    )
    parser.add_argument(
        "--produce-batch",
        type=int,
        default=int(os.getenv("LAB5_PRODUCE_BATCH", "1")),
        help="Events per HTTP POST to Pandaproxy (1 for single, 5-20 for high EPS)",
    )


@events.test_start.add_listener
def _on_test_start(environment, **kwargs) -> None:
    global _TELEMETRY
    opts = environment.parsed_options
    if opts is not None:
        _RUN_CONFIG["run_id"] = getattr(opts, "run_id", _RUN_CONFIG["run_id"])
        _RUN_CONFIG["target_topic"] = getattr(opts, "target_topic", _RUN_CONFIG["target_topic"])
        _RUN_CONFIG["trace_sample_rate"] = float(
            getattr(opts, "trace_sample_rate", _RUN_CONFIG["trace_sample_rate"])
        )
        _RUN_CONFIG["produce_batch"] = max(
            1, int(getattr(opts, "produce_batch", _RUN_CONFIG["produce_batch"]))
        )

    if _TELEMETRY is None:
        _TELEMETRY = init_telemetry(
            _SETTINGS,
            service_name="lab5-locust-producer",
            sample_rate=float(_RUN_CONFIG["trace_sample_rate"]),
        )
    else:
        _TELEMETRY.sample_rate = float(_RUN_CONFIG["trace_sample_rate"])


@events.quitting.add_listener
def _on_quitting(environment, **kwargs) -> None:
    if _TELEMETRY is not None:
        _TELEMETRY.shutdown()


class BaseSecurityEndpointUser(HttpUser):
    """Simulates a corporate endpoint / EDR agent streaming telemetry via Pandaproxy."""

    abstract = True
    host = _SETTINGS.pandaproxy_url
    # Each simulated endpoint emits ~5 requests/sec (scale via Users count!)
    wait_time = constant_throughput(5.0)
    is_compromised: bool = False

    def _emit_events(self) -> None:
        topic = str(_RUN_CONFIG["target_topic"])
        run_id = str(_RUN_CONFIG["run_id"])
        profile = str(_RUN_CONFIG["profile"])
        batch_n = int(_RUN_CONFIG["produce_batch"])
        headers = {"Content-Type": VND_KAFKA_JSON_V2, "Accept": VND_KAFKA_V2}

        records = []
        now_ms = epoch_ms()

        sample_trace = _TELEMETRY is not None and _TELEMETRY.should_trace(
            force=self.is_compromised and random.random() < 0.25
        )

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


# ---------------------------------------------------------------------
# Optional automated LoadTestShape profiles (enabled via --shape)
# ---------------------------------------------------------------------
_SHAPE_SCHEDULES: dict[str, list[tuple[int, int, float]]] = {
    # (end_second, target_users, spawn_rate)  -- each user sends ~5 req/s
    "normal": [(60, 5, 5.0)],                                          # ~25 EPS steady
    "burst": [(10, 5, 5.0), (25, 40, 20.0), (45, 5, 20.0)],            # 25 -> 200 -> 25 EPS
    "sustained": [(60, 50, 25.0)],                                     # ~250 EPS sustained
    "attack_surge": [(10, 5, 5.0), (40, 40, 20.0), (55, 5, 20.0)],    # burst with a longer peak; use with --produce-batch 5
    "step": [(15, 10, 10.0), (30, 25, 15.0), (45, 50, 20.0), (60, 80, 25.0)],
}

if _SELECTED_SHAPE and _SELECTED_SHAPE not in _SHAPE_SCHEDULES:
    sys.exit(f"Unknown --shape '{_SELECTED_SHAPE}'. Choose from: {', '.join(_SHAPE_SCHEDULES)}")

if _SELECTED_SHAPE:
    _ACTIVE_STAGES = _SHAPE_SCHEDULES[_SELECTED_SHAPE]

    class LabWorkloadShape(LoadTestShape):
        """Automated Lab 2b-inspired load profile (selected with --shape)."""

        def tick(self):
            elapsed = self.get_run_time()
            for end_sec, users, spawn_rate in _ACTIVE_STAGES:
                if elapsed < end_sec:
                    return (users, spawn_rate)
            return None

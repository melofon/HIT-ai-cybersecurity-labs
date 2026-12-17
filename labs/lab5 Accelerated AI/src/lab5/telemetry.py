from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Any

from opentelemetry import logs, metrics, propagate, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from lab5.config import Settings


@dataclass
class TelemetryBundle:
    tracer: trace.Tracer
    meter: metrics.Meter
    otel_logger: logs.Logger
    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    logger_provider: LoggerProvider
    sample_rate: float

    # Standard pipeline metric instruments
    events_processed: Any
    anomalies_detected: Any
    attacks_scored: Any
    true_positives: Any
    events_produced: Any
    queue_wait_ms: Any
    preprocess_ms: Any
    inference_ms: Any
    enrich_ms: Any
    e2e_latency_ms: Any
    batch_size_hist: Any
    throughput_eps: Any
    utilization_pct: Any
    cpu_pct: Any
    consumer_lag: Any
    health_level: Any

    def should_trace(self) -> bool:
        if self.sample_rate >= 1.0:
            return True
        if self.sample_rate <= 0.0:
            return False
        return random.random() < self.sample_rate

    def emit_alert_log(self, message: str, attributes: dict[str, Any]) -> None:
        now_ns = time.time_ns()
        self.otel_logger.emit(
            timestamp=now_ns,
            observed_timestamp=now_ns,
            severity_number=SeverityNumber.WARN,
            severity_text="WARN",
            event_name="security.anomaly",
            body=message,
            attributes=attributes,
        )

    def shutdown(self) -> None:
        self.tracer_provider.shutdown()
        self.meter_provider.shutdown()
        self.logger_provider.shutdown()


def init_telemetry(
    settings: Settings,
    *,
    service_name: str,
    sample_rate: float = 0.10,
    metric_export_interval_ms: int = 2000,
) -> TelemetryBundle:
    """Initialize OpenTelemetry Traces + Metrics + Logs exporting via OTLP HTTP to ClickStack."""
    headers: dict[str, str] = {}
    if settings.clickstack_api_key:
        headers["authorization"] = settings.clickstack_api_key

    resource = Resource.create({"service.name": service_name})

    # 1. Traces
    tracer_provider = TracerProvider(resource=resource)
    span_exporter = OTLPSpanExporter(
        endpoint=f"{settings.otlp_endpoint}/v1/traces",
        headers=headers or None,
    )
    tracer_provider.add_span_processor(
        BatchSpanProcessor(span_exporter, schedule_delay_millis=1000, max_queue_size=8192, max_export_batch_size=512)
    )
    trace.set_tracer_provider(tracer_provider)
    tracer = trace.get_tracer(service_name)

    # 2. Metrics
    metric_exporter = OTLPMetricExporter(
        endpoint=f"{settings.otlp_endpoint}/v1/metrics",
        headers=headers or None,
    )
    metric_reader = PeriodicExportingMetricReader(
        metric_exporter, export_interval_millis=metric_export_interval_ms
    )
    # Fine-grained latency buckets spanning 0.05ms (Treelite) up to 120,000ms (overloaded baseline)
    latency_views = [
        View(
            instrument_name=name,
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 25.0, 50.0, 100.0, 150.0, 250.0, 350.0, 500.0, 750.0, 1000.0, 2500.0, 5000.0, 10000.0, 20000.0, 30000.0, 60000.0, 120000.0]
            ),
        )
        for name in ("lab5.queue_wait.ms", "lab5.preprocess.ms", "lab5.inference.ms", "lab5.enrich.ms", "lab5.e2e_latency.ms")
    ]
    meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader], views=latency_views)
    metrics.set_meter_provider(meter_provider)
    meter = metrics.get_meter(service_name)

    # 3. Structured Logs (SIEM alerts)
    logger_provider = LoggerProvider(resource=resource)
    log_exporter = OTLPLogExporter(
        endpoint=f"{settings.otlp_endpoint}/v1/logs",
        headers=headers or None,
    )
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter, schedule_delay_millis=1000, max_queue_size=8192))
    logs.set_logger_provider(logger_provider)
    otel_logger = logs.get_logger(f"lab5.alerts.{service_name}")

    return TelemetryBundle(
        tracer=tracer,
        meter=meter,
        otel_logger=otel_logger,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        logger_provider=logger_provider,
        sample_rate=sample_rate,
        events_processed=meter.create_counter("lab5.events.processed", unit="1", description="Total events processed by worker"),
        attacks_scored=meter.create_counter("lab5.attacks.scored", unit="1", description="Synthetic attacks scored"),
        true_positives=meter.create_counter("lab5.attacks.detected", unit="1", description="Correctly flagged attacks"),
        anomalies_detected=meter.create_counter("lab5.anomalies.detected", unit="1", description="Total anomalies detected"),
        events_produced=meter.create_counter("lab5.events.produced", unit="1", description="Total events produced by Locust"),
        queue_wait_ms=meter.create_histogram("lab5.queue_wait.ms", unit="ms", description="Time spent waiting in Redpanda queue"),
        preprocess_ms=meter.create_histogram("lab5.preprocess.ms", unit="ms", description="Feature encoding latency per batch"),
        inference_ms=meter.create_histogram("lab5.inference.ms", unit="ms", description="ML inference latency per batch"),
        enrich_ms=meter.create_histogram("lab5.enrich.ms", unit="ms", description="Simulated threat-intel lookup time per event"),
        e2e_latency_ms=meter.create_histogram("lab5.e2e_latency.ms", unit="ms", description="End-to-end latency from producer to scored alert"),
        batch_size_hist=meter.create_histogram("lab5.batch.size", unit="1", description="Consumed batch size"),
        throughput_eps=meter.create_gauge("lab5.worker.throughput_eps", unit="1/s", description="Worker rolling throughput (events/sec)"),
        utilization_pct=meter.create_gauge("lab5.worker.utilization_pct", unit="%", description="Worker busy-time utilization percentage"),
        cpu_pct=meter.create_gauge("lab5.worker.cpu_pct", unit="%", description="Worker process CPU usage"),
        consumer_lag=meter.create_gauge("lab5.consumer.lag", unit="1", description="Events waiting in the partitions owned by this worker (sum over workers = backlog)"),
        health_level=meter.create_gauge("lab5.pipeline.health_level", unit="1", description="0=NORMAL, 1=HIGH_LOAD, 2=OVERLOADED"),
    )


def inject_trace_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def extract_trace_context(carrier: dict[str, str] | None):
    if not carrier:
        return None
    return propagate.extract(carrier)


def compute_health_level(utilization_pct: float, consumer_lag: int) -> tuple[int, str]:
    """Mirror Lab 2b health semantics: 0=NORMAL, 1=HIGH_LOAD, 2=OVERLOADED."""
    if utilization_pct >= 90.0 or consumer_lag >= 400:
        return 2, "OVERLOADED"
    if utilization_pct >= 70.0 or consumer_lag >= 150:
        return 1, "HIGH_LOAD"
    return 0, "NORMAL"

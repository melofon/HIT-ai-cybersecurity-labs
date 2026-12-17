from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
import typer
from rich.console import Console
from rich.table import Table

from lab5.config import SLA_MAX_LAG, SLA_P95_E2E_MS, Settings, load_settings

app = typer.Typer(help="Query ClickHouse (inside ClickStack) and export Lab 5 run comparisons to CSV.")
console = Console()


def _query_clickhouse(settings: Settings, sql: str) -> list[dict[str, Any]]:
    """Run a read-only SELECT query against ClickHouse HTTP (:8123) and return JSON rows."""
    resp = httpx.post(
        settings.clickhouse_url,
        params={
            "user": settings.clickhouse_user,
            "password": settings.clickhouse_password,
            "default_format": "JSONEachRow",
        },
        content=sql.encode("utf-8"),
        timeout=15.0,
    )
    resp.raise_for_status()
    rows: list[dict[str, Any]] = []
    for line in resp.text.splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _histogram_quantile(bounds: list[float], counts: list[int], q: float) -> float:
    """Compute linear-interpolated quantile from OTel explicit histogram buckets."""
    total = sum(counts)
    if total <= 0 or not counts:
        return 0.0
    target = total * q
    cum = 0
    prev_bound = 0.0
    for i, c in enumerate(counts):
        cum += c
        upper = bounds[i] if i < len(bounds) else (bounds[-1] * 1.5 if bounds else 0.0)
        if cum >= target:
            if c <= 0:
                return float(upper)
            frac = (target - (cum - c)) / c
            return float(prev_bound + frac * (upper - prev_bound))
        prev_bound = upper
    return float(bounds[-1]) if bounds else 0.0


def sla_status(p95_ms, lag, p95_limit=SLA_P95_E2E_MS, lag_limit=SLA_MAX_LAG):
    if pd.isna(p95_ms) or pd.isna(lag):
        return "NO DATA"
    return "PASS" if p95_ms <= p95_limit and lag <= lag_limit else "FAIL"


def detection_scores(attacks, hits, alerts):
    """Recall is conditional on reaching inference. Unscored events have no verdict."""
    if attacks is None or hits is None:
        return dict(false_positives=None, missed_attacks=None, precision_pct=None, recall_pct=None)
    return dict(
        false_positives=alerts - hits, missed_attacks=attacks - hits,
        precision_pct=round(100 * hits / alerts, 1) if alerts else None,
        recall_pct=round(100 * hits / attacks, 1) if attacks else None,
    )


def fetch_run_summary(settings: Settings, run_ids: list[str] | None = None) -> pd.DataFrame:
    """Aggregate all Lab 5 experiments from ClickHouse OTel tables (handles cumulative temporality)."""
    run_filter = ""
    if run_ids:
        quoted = ", ".join(f"'{r.replace(chr(39), '')}'" for r in run_ids)
        run_filter = f"AND Attributes['run_id'] IN ({quoted})"

    # 1. Cumulative histograms: take latest snapshot per (run_id, engine, worker_id, StartTimeUnix, MetricName)
    hist_sql = f"""
    SELECT
        Attributes['run_id'] AS run_id,
        Attributes['engine'] AS engine,
        Attributes['worker_id'] AS worker_id,
        StartTimeUnix,
        MetricName AS metric,
        argMax(Count, TimeUnix) AS cnt,
        argMax(Sum, TimeUnix) AS total_sum,
        max(Max) AS max_val,
        argMax(BucketCounts, TimeUnix) AS buckets,
        argMax(ExplicitBounds, TimeUnix) AS bounds
    FROM otel_metrics_histogram
    WHERE MetricName IN (
        'lab5.queue_wait.ms',
        'lab5.preprocess.ms',
        'lab5.inference.ms',
        'lab5.enrich.ms',
        'lab5.e2e_latency.ms',
        'lab5.batch.size'
    )
    AND Attributes['run_id'] != ''
    {run_filter}
    GROUP BY run_id, engine, worker_id, StartTimeUnix, metric
    """
    hist_rows = _query_clickhouse(settings, hist_sql)

    # 2. Cumulative counters: events processed & anomalies detected
    sum_sql = f"""
    SELECT
        run_id,
        engine,
        metric,
        sum(final_val) AS total_val,
        min(start_ts) AS first_ts,
        max(end_ts) AS last_ts
    FROM (
        SELECT
            Attributes['run_id'] AS run_id,
            Attributes['engine'] AS engine,
            Attributes['worker_id'] AS worker_id,
            StartTimeUnix AS start_ts,
            MetricName AS metric,
            max(Value) AS final_val,
            max(TimeUnix) AS end_ts
        FROM otel_metrics_sum
        WHERE MetricName IN ('lab5.events.processed', 'lab5.anomalies.detected',
                             'lab5.attacks.scored', 'lab5.attacks.detected')
        AND Attributes['run_id'] != ''
        {run_filter}
        GROUP BY run_id, engine, worker_id, start_ts, metric
    )
    GROUP BY run_id, engine, metric
    """
    sum_rows = _query_clickhouse(settings, sum_sql)

    # 3. Gauges. Every worker reports its own throughput and lag, so sum them per 4 s step first,
    #    then take average / peak over time. Utilization is averaged over workers.
    gauge_sql = f"""
    SELECT
        run_id,
        engine,
        metric,
        avgIf(value, value > 0) AS avg_val,
        max(value) AS max_val,
        max(workers) AS n_workers
    FROM (
        SELECT
            run_id,
            engine,
            metric,
            step,
            if(metric IN ('lab5.worker.throughput_eps', 'lab5.consumer.lag'), sum(v),
               if(metric = 'lab5.worker.utilization_pct', avg(v), max(v))) AS value,
            count() AS workers
        FROM (
            SELECT
                Attributes['run_id'] AS run_id,
                Attributes['engine'] AS engine,
                MetricName AS metric,
                Attributes['worker_id'] AS worker_id,
                toStartOfInterval(TimeUnix, INTERVAL 4 SECOND) AS step,
                avg(Value) AS v
            FROM otel_metrics_gauge
            WHERE MetricName IN (
                'lab5.worker.throughput_eps',
                'lab5.worker.utilization_pct',
                'lab5.consumer.lag',
                'lab5.pipeline.health_level'
            )
            AND Attributes['run_id'] != ''
            {run_filter}
            GROUP BY run_id, engine, metric, worker_id, step
        )
        GROUP BY run_id, engine, metric, step
    )
    GROUP BY run_id, engine, metric
    """
    gauge_rows = _query_clickhouse(settings, gauge_sql)

    # 4. Produced events from Locust (by run_id)
    prod_sql = f"""
    SELECT
        run_id,
        sum(final_val) AS produced_events
    FROM (
        SELECT
            Attributes['run_id'] AS run_id,
            StartTimeUnix,
            max(Value) AS final_val
        FROM otel_metrics_sum
        WHERE MetricName = 'lab5.events.produced'
        AND Attributes['run_id'] != ''
        {run_filter}
        GROUP BY run_id, StartTimeUnix
    )
    GROUP BY run_id
    """
    prod_rows = _query_clickhouse(settings, prod_sql)
    produced_by_run = {r["run_id"]: int(float(r["produced_events"])) for r in prod_rows}

    config_rows = _query_clickhouse(settings, """
        SELECT LogAttributes['lab5.run_id'] AS run_id,
               argMax(LogAttributes, Timestamp) AS config
        FROM otel_logs WHERE EventName = 'lab5.run.start'
        GROUP BY run_id
    """)
    configs = {row["run_id"]: row["config"] for row in config_rows}

    # Combine into a tidy per-(run_id, engine) table
    keys: set[tuple[str, str]] = set()
    for r in hist_rows:
        keys.add((r["run_id"], r["engine"]))
    for r in sum_rows:
        keys.add((r["run_id"], r["engine"]))
    for r in gauge_rows:
        keys.add((r["run_id"], r["engine"]))

    if not keys:
        return pd.DataFrame()

    # Merge histograms across worker instances / restarts
    hist_agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in hist_rows:
        k = (r["run_id"], r["engine"], r["metric"])
        entry = hist_agg.setdefault(
            k, {"cnt": 0, "sum": 0.0, "max": 0.0, "bounds": [], "buckets": []}
        )
        entry["cnt"] += int(r["cnt"])
        entry["sum"] += float(r["total_sum"])
        entry["max"] = max(entry["max"], float(r["max_val"]))
        bounds = [float(b) for b in (r.get("bounds") or [])]
        buckets = [int(c) for c in (r.get("buckets") or [])]
        if bounds and not entry["bounds"]:
            entry["bounds"] = bounds
            entry["buckets"] = buckets
        elif bounds == entry["bounds"] and len(buckets) == len(entry["buckets"]):
            entry["buckets"] = [a + b for a, b in zip(entry["buckets"], buckets)]

    sum_map = {(r["run_id"], r["engine"], r["metric"]): r for r in sum_rows}
    gauge_map = {(r["run_id"], r["engine"], r["metric"]): r for r in gauge_rows}

    records: list[dict[str, Any]] = []
    for run_id, engine in sorted(keys):
        def _h_mean(m: str) -> float:
            e = hist_agg.get((run_id, engine, m))
            return round(e["sum"] / e["cnt"], 2) if (e and e["cnt"] > 0) else 0.0

        def _h_q(m: str, q: float) -> float:
            e = hist_agg.get((run_id, engine, m))
            if not e or not e["buckets"]:
                return 0.0
            # Interpolation inside a wide bucket can overshoot the largest value really observed
            return round(min(_histogram_quantile(e["bounds"], e["buckets"], q), e["max"]), 2)

        def _h_max(m: str) -> float:
            e = hist_agg.get((run_id, engine, m))
            return round(e["max"], 2) if e else 0.0

        proc_entry = sum_map.get((run_id, engine, "lab5.events.processed"), {})
        anom_entry = sum_map.get((run_id, engine, "lab5.anomalies.detected"), {})
        thr_entry = gauge_map.get((run_id, engine, "lab5.worker.throughput_eps"), {})
        util_entry = gauge_map.get((run_id, engine, "lab5.worker.utilization_pct"), {})
        lag_entry = gauge_map.get((run_id, engine, "lab5.consumer.lag"), {})
        health_entry = gauge_map.get((run_id, engine, "lab5.pipeline.health_level"), {})

        e2e_p95 = _h_q("lab5.e2e_latency.ms", 0.95)
        e2e_p99 = _h_q("lab5.e2e_latency.ms", 0.99)
        max_lag = int(round(float(lag_entry.get("max_val") or 0.0)))
        peak_health = int(round(float(health_entry.get("max_val") or 0.0)))
        health_label = {0: "NORMAL", 1: "HIGH_LOAD", 2: "OVERLOADED"}.get(peak_health, "UNKNOWN")
        if not lag_entry:
            max_lag = None
        if (run_id, engine, "lab5.e2e_latency.ms") not in hist_agg:
            e2e_p95 = e2e_p99 = None
        config = configs.get(run_id, {})
        alerts = int(float(anom_entry.get("total_val", 0)))

        def counter(metric):
            row = sum_map.get((run_id, engine, metric))
            return int(float(row["total_val"])) if row else None

        attacks = counter("lab5.attacks.scored")
        hits = counter("lab5.attacks.detected")

        records.append(
            {
                "run_id": run_id,
                "engine": engine,
                "sla_status": sla_status(e2e_p95, max_lag),
                "sla_p95_ms": SLA_P95_E2E_MS,
                "sla_lag": SLA_MAX_LAG,
                **{key: config.get("lab5." + key) for key in (
                    "shape", "requests_per_user", "attack_percent", "produce_batch", "target_topic",
                    "batch_size", "threads", "enrich_ms", "max_wait_ms", "max_batch_size",
                    "trace_sample_rate", "drain_seconds",
                )},
                "peak_health": health_label,
                "workers": int(thr_entry.get("n_workers", 1) or 1),
                "produced_events": produced_by_run.get(run_id, 0),
                "processed_events": int(float(proc_entry.get("total_val", 0))),
                "anomalies_detected": alerts,
                "attacks_scored": attacks,
                "true_positives": hits,
                **detection_scores(attacks, hits, alerts),
                "avg_batch_size": _h_mean("lab5.batch.size"),
                "avg_throughput_eps": round(float(thr_entry.get("avg_val") or 0.0), 1),
                "peak_throughput_eps": round(float(thr_entry.get("max_val") or 0.0), 1),
                "avg_util_pct": round(float(util_entry.get("avg_val") or 0.0), 1),
                "max_util_pct": round(float(util_entry.get("max_val") or 0.0), 1),
                "max_consumer_lag": max_lag,
                "mean_queue_wait_ms": _h_mean("lab5.queue_wait.ms"),
                "mean_preprocess_ms": _h_mean("lab5.preprocess.ms"),
                "mean_inference_ms": _h_mean("lab5.inference.ms"),
                "mean_enrich_ms": _h_mean("lab5.enrich.ms"),
                "mean_e2e_ms": _h_mean("lab5.e2e_latency.ms"),
                "p95_e2e_ms": e2e_p95,
                "p99_e2e_ms": e2e_p99,
                "max_e2e_ms": _h_max("lab5.e2e_latency.ms"),
            }
        )

    return pd.DataFrame(records)


def fetch_timeseries(settings: Settings, run_ids: list[str] | None = None) -> pd.DataFrame:
    """Fetch 4-second time-series (summed over workers) for throughput, lag, and utilization from ClickHouse."""
    run_filter = ""
    if run_ids:
        quoted = ", ".join(f"'{r.replace(chr(39), '')}'" for r in run_ids)
        run_filter = f"AND Attributes['run_id'] IN ({quoted})"

    sql = f"""
    SELECT
        ts,
        run_id,
        engine,
        metric,
        if(metric = 'lab5.worker.utilization_pct', avg(v), sum(v)) AS value
    FROM (
        SELECT
            toStartOfInterval(TimeUnix, INTERVAL 4 SECOND) AS ts,
            Attributes['run_id'] AS run_id,
            Attributes['engine'] AS engine,
            Attributes['worker_id'] AS worker_id,
            MetricName AS metric,
            avg(Value) AS v
        FROM otel_metrics_gauge
        WHERE MetricName IN (
            'lab5.worker.throughput_eps',
            'lab5.consumer.lag',
            'lab5.worker.utilization_pct'
        )
        AND Attributes['run_id'] != ''
        {run_filter}
        GROUP BY ts, run_id, engine, worker_id, metric
    )
    GROUP BY ts, run_id, engine, metric
    ORDER BY ts ASC
    """
    rows = _query_clickhouse(settings, sql)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    df["value"] = df["value"].astype(float)
    return df


def fetch_mitre_breakdown(settings: Settings, run_ids: list[str] | None = None) -> pd.DataFrame:
    """Fetch detected security alerts grouped by run_id and MITRE ATT&CK tactic/technique."""
    run_filter = ""
    if run_ids:
        quoted = ", ".join(f"'{r.replace(chr(39), '')}'" for r in run_ids)
        run_filter = f"AND LogAttributes['lab5.run_id'] IN ({quoted})"

    sql = f"""
    SELECT
        fields['lab5.run_id'] AS run_id,
        fields['mitre.tactic'] AS mitre_tactic,
        fields['mitre.technique'] AS mitre_technique,
        count() AS alerts,
        uniqExact(fields['host.name']) AS hosts,
        countIf(toFloat64OrNull(fields['lab5.e2e_latency_ms']) > {SLA_P95_E2E_MS}) AS late_alerts,
        sum(retries) AS duplicate_rows,
        countIf(trace_id != '') AS traced,
        round(quantile(0.95)(toFloat64OrNull(fields['lab5.e2e_latency_ms'])), 1) AS p95_ms,
        round(avg(toFloat64OrZero(fields['ml.anomaly_score'])), 4) AS avg_score
    FROM (
        SELECT any(LogAttributes) AS fields, any(TraceId) AS trace_id, count() - 1 AS retries
        FROM otel_logs
        WHERE EventName = 'security.anomaly'
        AND LogAttributes['lab5.run_id'] != ''
        {run_filter}
        GROUP BY LogAttributes['lab5.run_id'], LogAttributes['event.id']
    )
    GROUP BY run_id, mitre_tactic, mitre_technique
    ORDER BY run_id, alerts DESC
    """
    rows = _query_clickhouse(settings, sql)
    df = pd.DataFrame(rows)
    if not df.empty:
        for col in ("alerts", "hosts", "late_alerts", "traced", "duplicate_rows"):
            df[col] = pd.to_numeric(df[col])
    return df


@app.command()
def main(
    runs: list[str] = typer.Option(None, "--run", "-r", help="Filter by specific run_id(s)"),
    output: Path = typer.Option(Path("exports/lab5_comparison.csv"), "--output", "-o", help="Output CSV path"),
) -> None:
    settings = load_settings()
    df = fetch_run_summary(settings, run_ids=runs or None)
    if df.empty:
        console.print("[yellow]No Lab 5 metrics found in ClickHouse yet.[/yellow]")
        raise typer.Exit(code=0)

    output.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output, index=False)

    table = Table(title="Lab 5 Experiment Comparison (from ClickStack / ClickHouse)")
    show_cols = [
        "run_id",
        "engine",
        "processed_events",
        "peak_throughput_eps",
        "max_consumer_lag",
        "mean_inference_ms",
        "mean_queue_wait_ms",
        "p95_e2e_ms",
        "peak_health",
        "sla_status",
    ]
    for col in show_cols:
        table.add_column(col, justify="right" if col not in ("run_id", "engine", "peak_health", "sla_status") else "left")
    for _, row in df.iterrows():
        table.add_row(*[str(row[c]) for c in show_cols])

    console.print(table)
    console.print(f"\n[green]Saved CSV to:[/green] {output.resolve()}")


if __name__ == "__main__":
    app()

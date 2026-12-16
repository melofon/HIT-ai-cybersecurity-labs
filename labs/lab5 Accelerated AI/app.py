from __future__ import annotations

import json
import os

import httpx
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from lab5.config import load_settings
from lab5.export import fetch_mitre_breakdown, fetch_run_summary, fetch_timeseries
from lab5.train import run_offline_benchmark, train_and_export

st.set_page_config(
    page_title="Lab 5 — High-Load ML Infrastructure Pipeline",
    page_icon="⚡",
    layout="wide",
)

settings = load_settings()


def _ping(url: str, *, params: dict | None = None) -> bool:
    try:
        r = httpx.get(url, params=params, timeout=1.0)
        return r.status_code < 500
    except httpx.HTTPError:
        return False


def _server_health() -> dict | None:
    try:
        r = httpx.get(f"{settings.inference_server_url}/health", timeout=1.0)
        if r.status_code == 200:
            return r.json()
    except httpx.HTTPError:
        pass
    return None


# ---------------------------------------------------------------------
# Sidebar: Infrastructure Status & 4-Stage CLI Cheat Sheet
# ---------------------------------------------------------------------
with st.sidebar:
    st.header("⚡ Lab 5 Services")
    rp_ok = _ping(f"{settings.pandaproxy_url}/topics")
    cs_ok = _ping(settings.clickstack_ui_url)
    ch_ok = _ping(
        settings.clickhouse_url,
        params={"user": settings.clickhouse_user, "password": settings.clickhouse_password, "query": "SELECT 1"},
    )
    loc_ok = _ping(settings.locust_ui_url)
    srv_info = _server_health()

    st.markdown(
        f"- Redpanda Pandaproxy (`:8082`): {'🟢 UP' if rp_ok else '🔴 DOWN'}\n"
        f"- ClickStack UI (`:8080`): {'🟢 UP' if cs_ok else '🔴 DOWN'}\n"
        f"- ClickHouse HTTP (`:8123`): {'🟢 UP' if ch_ok else '🔴 DOWN'}\n"
        f"- Locust Load UI (`:8089`): {'🟢 UP' if loc_ok else '⚪ Stopped'}\n"
        f"- Dynamic Batch Server (`:8095`): {'🟢 UP' if srv_info else '⚪ Stopped (Stage 3)'}"
    )

    if srv_info:
        st.caption(
            f"Server batches: **{srv_info['total_batches']}** | "
            f"Avg dynamic batch: **{srv_info['avg_dynamic_batch_rows']} rows** "
            f"(max={srv_info['max_batch_size']}, wait={srv_info['max_wait_ms']}ms)"
        )

    st.link_button("Open ClickStack UI (:8080)", settings.clickstack_ui_url, width="stretch")
    st.link_button(
        "Import Lab 5 Dashboard in ClickStack",
        f"{settings.clickstack_ui_url}/dashboards/import",
        width="stretch",
    )
    st.link_button("Open Locust Load UI (:8089)", settings.locust_ui_url, width="stretch")

    st.divider()
    st.subheader("Experiment Sequence")
    st.code(
        "# Stage 0: Naive 1-by-1 Baseline\n"
        "uv run lab5-worker --engine sklearn-single --batch-size 1 --topic secops.raw.1p --run-id exp0_baseline\n\n"
        "# Stage 1: In-Process Micro-Batching\n"
        "uv run lab5-worker --engine sklearn-batch --batch-size 64 --topic secops.raw.1p --run-id exp1_batch\n\n"
        "# Stage 2: Compiled Treelite C++ Runtime\n"
        "uv run lab5-worker --engine treelite --batch-size 64 --topic secops.raw.1p --run-id exp2_treelite\n\n"
        "# Stage 3: Decoupled Dynamic Batch Server\n"
        "uv run lab5-server --max-batch-size 64 --max-wait-ms 15\n"
        "uv run lab5-worker --engine remote --batch-size 16 --topic secops.raw.4p --workers 4 --run-id exp3_dynbatch\n\n"
        "# Stage 4: Scaled In-Process Treelite (4p, 4w)\n"
        "uv run lab5-worker --engine treelite --batch-size 64 --topic secops.raw.4p --workers 4 --threads 1 --run-id exp4_scaled\n\n"
        "# Locust Web UI (:8089)\n"
        "uv run locust -f src/lab5/locustfile.py",
        language="bash",
    )

st.title("⚡ Lab 5 — High-Load ML Infrastructure Pipeline")
st.caption(
    "Pure CPU high-load ML engineering (no GPU, no heavy DL containers). "
    "Use **Tab 1** before streaming to train & benchmark Treelite, run live load in **Locust (:8089)** + **ClickStack (:8080)**, "
    "and use **Tab 2** afterward to compare runs and export CSV."
)

tab_model, tab_compare = st.tabs(["1. Model & Batch Benchmark (Before)", "2. Run Comparison & SLA Export (After)"])

# ---------------------------------------------------------------------
# TAB 1: Train IsolationForest -> Treelite (.tl) + Offline CPU Benchmark
# ---------------------------------------------------------------------
with tab_model:
    st.subheader("Train IsolationForest & Export Universal Treelite Checkpoint (.tl)")

    c1, c2, c3 = st.columns([1, 1, 1])
    with c1:
        n_estimators = st.slider("Number of Trees (`n_estimators`)", min_value=50, max_value=400, value=250, step=50)
    with c2:
        contamination = st.slider("Expected Contamination Ratio", min_value=0.04, max_value=0.15, value=0.08, step=0.01)
    with c3:
        st.write("")
        train_clicked = st.button("🚀 Train & Export to Treelite (.tl)", type="primary", width="stretch")

    meta_path = settings.models_dir / "model_meta.json"
    if train_clicked:
        with st.spinner("Training IsolationForest and exporting Treelite checkpoint..."):
            meta = train_and_export(
                settings.models_dir,
                n_estimators=n_estimators,
                contamination=contamination,
            )
            st.session_state["last_meta"] = meta
        st.success(f"Saved `iforest_pipeline.joblib` + `iforest.tl` to `{settings.models_dir.resolve()}`")

    meta = st.session_state.get("last_meta")
    if meta is None and meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))

    if meta:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Test F1 Score", f"{meta['test_f1']:.4f}")
        m2.metric("Trees (`n_estimators`)", str(meta["n_estimators"]))
        m3.metric("Treelite vs sklearn max |Δ|", f"{meta['treelite_max_abs_diff']:.2e}")
        m4.metric("Local CPU Cores", str(meta.get("cpu_cores", os.cpu_count() or 1)))
    else:
        st.info("No trained model found yet. Click **Train & Export to Treelite (.tl)** above (or run `uv run lab5-train`).")

    st.divider()
    st.subheader("Offline CPU Batching Benchmark (`sklearn` vs `Treelite 1T` vs `Treelite Auto`)")
    st.caption(
        "Measure pure feature encoding + inference throughput before streaming. "
        "Watch how **micro-batching** + **Treelite C++ GTIL** cut inference latency by orders of magnitude — exposing **Amdahl's Law**."
    )

    if st.button("⏱️ Run Offline CPU Benchmark", disabled=(meta is None)):
        with st.spinner("Benchmarking CPU engines across batch sizes (1, 16, 64, 256, 1024)..."):
            bench_df = run_offline_benchmark(settings.models_dir)
            st.session_state["bench_df"] = bench_df

    bench_df: pd.DataFrame | None = st.session_state.get("bench_df")
    if bench_df is not None and not bench_df.empty:
        g1, g2 = st.columns(2)
        with g1:
            fig_eps = px.line(
                bench_df,
                x="batch_size",
                y="throughput_eps",
                color="engine",
                markers=True,
                log_x=True,
                log_y=True,
                title="Throughput (EPS) vs Batch Size (log-log)",
                labels={"batch_size": "Batch Size", "throughput_eps": "Throughput (events/sec)"},
            )
            st.plotly_chart(fig_eps, width="stretch")

        with g2:
            b64 = bench_df[bench_df["batch_size"].isin([1, 16, 64])].copy()
            b64["label"] = b64["engine"] + " (b=" + b64["batch_size"].astype(str) + ")"
            b64["prep_per_ev"] = b64["preprocess_ms"] / b64["batch_size"]
            b64["inf_per_ev"] = b64["inference_ms"] / b64["batch_size"]
            fig_amdahl = go.Figure()
            fig_amdahl.add_bar(name="Preprocess (ms/event)", x=b64["label"], y=b64["prep_per_ev"])
            fig_amdahl.add_bar(name="Inference (ms/event)", x=b64["label"], y=b64["inf_per_ev"])
            fig_amdahl.update_layout(
                barmode="stack",
                yaxis_type="log",
                title="Amdahl's Law: Preprocess vs Inference Time (ms/event, log)",
                yaxis_title="ms per event",
            )
            st.plotly_chart(fig_amdahl, width="stretch")

        st.dataframe(bench_df, width="stretch", hide_index=True)

# ---------------------------------------------------------------------
# TAB 2: ClickHouse Run Comparison, SLA Verdict & CSV Export
# ---------------------------------------------------------------------
with tab_compare:
    st.subheader("Compare High-Load Runs from ClickStack (ClickHouse)")

    top_l, top_m, top_r = st.columns([1, 1, 1])
    with top_l:
        sla_p95_limit = st.number_input("SLA Limit: Max p95 E2E Latency (ms)", min_value=20, max_value=5000, value=350, step=25)
    with top_m:
        sla_lag_limit = st.number_input("SLA Limit: Max Consumer Lag (events)", min_value=10, max_value=2000, value=150, step=25)
    with top_r:
        st.write("")
        if st.button("🔄 Refresh from ClickHouse", width="stretch"):
            st.rerun()

    if not ch_ok:
        st.error("Cannot reach ClickHouse at `:8123`. Start infrastructure first: `docker compose up -d`.")
    else:
        summary_df = fetch_run_summary(settings)
        if summary_df.empty:
            st.info(
                "No experiment runs recorded in ClickStack yet. Start a worker (`uv run lab5-worker ...`) "
                "and run a load test in Locust (`:8089`), then click **Refresh from ClickHouse**."
            )
        else:
            all_runs = sorted(summary_df["run_id"].unique().tolist())
            default_runs = [r for r in all_runs if not r.startswith("smoke")] or all_runs
            selected_runs = st.multiselect("Select experiment `run_id`s to compare", options=all_runs, default=default_runs)

            filtered = summary_df[summary_df["run_id"].isin(selected_runs)].copy() if selected_runs else summary_df.copy()
            filtered["sla_status"] = filtered.apply(
                lambda r: "PASS"
                if (float(r["p95_e2e_ms"]) <= sla_p95_limit and int(r["max_consumer_lag"]) <= sla_lag_limit)
                else "FAIL",
                axis=1,
            )

            st.dataframe(filtered, width="stretch", hide_index=True)

            csv_bytes = filtered.to_csv(index=False).encode("utf-8")
            st.download_button(
                "📥 Download Lab 5 Comparison CSV",
                data=csv_bytes,
                file_name="Lab5_experiment_comparison.csv",
                mime="text/csv",
                type="primary",
            )

            ch1, ch2 = st.columns(2)
            with ch1:
                lat_melt = filtered.melt(
                    id_vars=["run_id", "engine"],
                    value_vars=["mean_queue_wait_ms", "mean_preprocess_ms", "mean_inference_ms", "p95_e2e_ms"],
                    var_name="metric",
                    value_name="ms",
                )
                lat_melt["run_label"] = lat_melt["run_id"] + " (" + lat_melt["engine"] + ")"
                fig_lat = px.bar(
                    lat_melt,
                    x="run_label",
                    y="ms",
                    color="metric",
                    barmode="group",
                    log_y=True,
                    title="Latency Decomposition by Run (ms, log scale)",
                )
                fig_lat.add_hline(y=sla_p95_limit, line_dash="dash", line_color="red", annotation_text=f"SLA p95 ({sla_p95_limit} ms)")
                st.plotly_chart(fig_lat, width="stretch")

            with ch2:
                fig_knee = px.scatter(
                    filtered,
                    x="peak_throughput_eps",
                    y="p95_e2e_ms",
                    size="processed_events",
                    color="engine",
                    text="run_id",
                    log_y=True,
                    title="Throughput vs p95 E2E Latency (Lower-Right = Better)",
                    labels={"peak_throughput_eps": "Peak Throughput (EPS)", "p95_e2e_ms": "p95 E2E Latency (ms)"},
                )
                fig_knee.update_traces(textposition="top center")
                fig_knee.add_hline(y=sla_p95_limit, line_dash="dash", line_color="red")
                st.plotly_chart(fig_knee, width="stretch")

            with st.expander("📈 Time-Series Preview (Throughput / Consumer Lag / Utilization)", expanded=False):
                ts_df = fetch_timeseries(settings, run_ids=selected_runs or None)
                if not ts_df.empty:
                    metric_pick = st.selectbox(
                        "Metric",
                        options=["lab5.worker.throughput_eps", "lab5.consumer.lag", "lab5.worker.utilization_pct"],
                    )
                    sub = ts_df[ts_df["metric"] == metric_pick].copy()
                    sub["series"] = sub["run_id"] + " (" + sub["engine"] + ")"
                    fig_ts = px.line(sub, x="ts", y="value", color="series", title=metric_pick)
                    st.plotly_chart(fig_ts, width="stretch")

            with st.expander("🛡️ Detected Security Alerts by MITRE ATT&CK Tactic (from ClickStack Logs)", expanded=True):
                mitre_df = fetch_mitre_breakdown(settings, run_ids=selected_runs or None)
                if mitre_df.empty:
                    st.caption("No MITRE alert logs found for the selected runs.")
                else:
                    st.dataframe(mitre_df, width="stretch", hide_index=True)

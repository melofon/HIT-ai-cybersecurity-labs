from __future__ import annotations

import json
import os

import httpx
import pandas as pd
import plotly.express as px
import streamlit as st

from lab5.config import SLA_MAX_LAG, SLA_P95_E2E_MS, load_settings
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
@st.fragment(run_every="10s")
def _service_status() -> bool:
    rp_ok = _ping(f"{settings.pandaproxy_url}/topics")
    cs_ok = _ping(settings.clickstack_ui_url)
    ch_ok = _ping(
        settings.clickhouse_url,
        params={"user": settings.clickhouse_user, "password": settings.clickhouse_password, "query": "SELECT 1"},
    )
    loc_ok = _ping(f"{settings.locust_ui_url}/stats/requests")
    srv_info = _server_health()

    st.markdown(
        f"- Redpanda Pandaproxy (`:8082`): {'🟢 UP' if rp_ok else '🔴 DOWN'}\n"
        f"- ClickStack UI (`:8080`): {'🟢 UP' if cs_ok else '🔴 DOWN'}\n"
        f"- ClickHouse HTTP (`:8123`): {'🟢 UP' if ch_ok else '🔴 DOWN'}\n"
        f"- Locust Load UI (`:8089`): {'🟢 UP' if loc_ok else '⚪ Stopped'}\n"
        f"- Dynamic Batch Server (`:8095`): {'🟢 UP' if srv_info else '⚪ Stopped (Stage 5)'}"
    )

    if srv_info:
        st.caption(
            f"Server batches: **{srv_info['total_batches']}** | "
            f"Avg dynamic batch: **{srv_info['avg_dynamic_batch_rows']} rows** "
            f"(max={srv_info['max_batch_size']}, wait={srv_info['max_wait_ms']}ms)"
        )
    return ch_ok


with st.sidebar:
    st.header("⚡ Lab 5 Services")
    ch_ok = _service_status()
    st.link_button("Open ClickStack UI (:8080)", settings.clickstack_ui_url, width="stretch")
    st.link_button(
        "Import Lab 5 Dashboard in ClickStack",
        f"{settings.clickstack_ui_url}/dashboards/import",
        width="stretch",
    )
    st.link_button("Open Locust Load UI (:8089)", settings.locust_ui_url, width="stretch")

    st.caption("Commands for every stage are in `STUDENT_GUIDE.md`.")

st.title("⚡ Lab 5 — High-Load ML Infrastructure Pipeline")
st.caption(
    "**Before** the load test: train the model and benchmark it offline (Tab 1). "
    "**During**: generate load in Locust and watch ClickStack. "
    "**After**: compare your runs and download the CSV (Tab 2)."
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
        "Watch how **micro-batching** + **Treelite C++ GTIL** cut the time per event. "
        "**Amdahl's Law:** speeding up inference helps only as long as inference dominates the total time."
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
            b64["Preprocess"] = 100 * b64["preprocess_ms"] / b64["total_ms"]
            b64["Inference"] = 100 - b64["Preprocess"]
            fig_amdahl = px.bar(
                b64,
                y="label",
                x=["Inference", "Preprocess"],
                orientation="h",
                title="Where the time goes: share of batch time (%)",
                labels={"value": "% of batch time", "label": "", "variable": ""},
            )
            fig_amdahl.update_yaxes(autorange="reversed")
            st.plotly_chart(fig_amdahl, width="stretch")

        st.dataframe(bench_df, width="stretch", hide_index=True)

# ---------------------------------------------------------------------
# TAB 2: ClickHouse Run Comparison, SLA Verdict & CSV Export
# ---------------------------------------------------------------------
with tab_compare:
    st.subheader("Compare High-Load Runs from ClickStack (ClickHouse)")

    top_l, top_m, top_r = st.columns([1, 1, 1])
    with top_l:
        sla_p95_limit = st.number_input("SLA Limit: Max p95 E2E Latency (ms)", min_value=50, max_value=60000, value=int(SLA_P95_E2E_MS), step=50)
    with top_m:
        sla_lag_limit = st.number_input("SLA Limit: Max Consumer Lag (events)", min_value=10, max_value=10000, value=SLA_MAX_LAG, step=50)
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
            selected_runs = st.multiselect(
                "Select `run_id`s to compare (2-6 runs are easy to read)", options=all_runs, default=all_runs[:6]
            )
            if not selected_runs:
                st.info("Select at least one `run_id`.")
                st.stop()

            filtered = summary_df[summary_df["run_id"].isin(selected_runs)].copy()
            filtered["sla_status"] = filtered.apply(
                lambda r: "PASS"
                if (float(r["p95_e2e_ms"]) <= sla_p95_limit and int(r["max_consumer_lag"]) <= sla_lag_limit)
                else "FAIL",
                axis=1,
            )

            key_cols = [
                "run_id", "sla_status", "engine", "workers", "peak_throughput_eps",
                "max_consumer_lag", "max_util_pct", "p95_e2e_ms",
            ]
            st.dataframe(
                filtered[key_cols].style.map(
                    lambda v: "color: #1a7f37; font-weight: 600" if v == "PASS" else "color: #c62828; font-weight: 600",
                    subset=["sla_status"],
                ).format(precision=1),
                width="stretch",
                hide_index=True,
            )
            with st.expander("All columns"):
                st.dataframe(filtered, width="stretch", hide_index=True)

            csv_bytes = filtered.to_csv(index=False).encode("utf-8")
            st.download_button(
                "📥 Download Lab 5 Comparison CSV",
                data=csv_bytes,
                file_name="lab5_comparison.csv",
                mime="text/csv",
                type="primary",
            )

            ch1, ch2 = st.columns(2)
            with ch1:
                lat_melt = filtered.melt(
                    id_vars=["run_id", "engine"],
                    value_vars=["mean_queue_wait_ms", "mean_preprocess_ms", "mean_inference_ms", "mean_enrich_ms"],
                    var_name="metric",
                    value_name="ms",
                )
                lat_melt = lat_melt[lat_melt["ms"] > 0]
                fig_lat = px.bar(
                    lat_melt,
                    x="run_id",
                    y="ms",
                    color="metric",
                    barmode="group",
                    log_y=True,
                    title="Where the time goes: mean ms per event (log scale)",
                )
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
                fig_knee.add_hline(
                    y=sla_p95_limit, line_dash="dash", line_color="red", annotation_text=f"SLA {sla_p95_limit} ms"
                )
                st.plotly_chart(fig_knee, width="stretch")

            with st.expander("📈 Time-Series Preview (Throughput / Consumer Lag / Utilization)", expanded=False):
                ts_df = fetch_timeseries(settings, run_ids=selected_runs)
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
                mitre_df = fetch_mitre_breakdown(settings, run_ids=selected_runs)
                if mitre_df.empty:
                    st.caption("No MITRE alert logs found for the selected runs.")
                else:
                    st.dataframe(mitre_df, width="stretch", hide_index=True)

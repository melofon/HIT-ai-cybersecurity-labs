# Lab 5 — High-Load ML Infrastructure Pipeline

A lightweight, **CPU-only** (no GPU, no PyTorch, only 2 Docker containers) high-load cybersecurity anomaly-detection laboratory designed to teach the core systems engineering patterns behind production ML/DL pipelines:

- **Redpanda + Pandaproxy (`:8082`)** — Kafka-compatible event streaming broker accessed purely via HTTP (no JVM, no C client compilation on Windows).
- **ClickStack (`clickhouse/clickstack-local`, `:8080`)** — all-in-one OpenTelemetry Collector (`:4318`) + ClickHouse (`:8123`) + HyperDX UI for unified **Metrics, Distributed Traces, and SIEM Alert Logs** (zero login/API-key friction).
- **Locust (`:8089`)** — industry-standard Python load generator simulating healthy workstations and compromised hosts under repeatable workload profiles (`normal`, `burst`, `sustained`, `attack_surge`, `step`).
- **4-Stage High-Load ML Acceleration & Serving Ladder (100% CPU, Windows / macOS / Linux):**
  - **Stage 0 (`sklearn-single`)** — naive 1-by-1 `DataFrame` + `IsolationForest` baseline.
  - **Stage 1 (`sklearn-batch`)** — vectorized NumPy micro-batching inside the consumer.
  - **Stage 2 (`treelite`)** — compiled C++ runtime (**Treelite GTIL**, ~2 MB package) executing the exact same `IsolationForest` from a portable `.tl` artifact.
  - **Stage 3 (`remote` + `lab5-server`)** — **Decoupled Dynamic Batching Inference Server** (mini-Triton pattern on `:8095`) that coalesces concurrent requests from multiple workers into shared Treelite batches and links its spans into the ClickStack Trace Waterfall.
  - **Stage 4 (`treelite` + 4 partitions + 4 workers)** — horizontal consumer-group scaling with CPU thread control (`--threads 1`) and trace sampling (`--trace-sample-rate`).
- **Local Python via `uv` + Thin Streamlit Companion (`:8501`)** — train/benchmark before streaming and compare runs / export CSV after streaming.

---

## Architecture

```text
                       ┌──────────── Docker Compose (2 containers) ────────────┐
┌──────────────────┐   │  HTTP POST (:8082)   ┌───────────────────────┐        │
│ Locust (uv)      │───┼─────────────────────►│ Redpanda              │        │
│ Web UI :8089     │   │  JSON + _meta.trace  │ • Pandaproxy  :8082   │        │
│ Normal/Attacker  │   │                      │ • Admin API   :9644   │        │
└──────────────────┘   │                      └───────────┬───────────┘        │
                       │                                  │ HTTP GET (:8082)   │
┌──────────────────┐   │                                  │ (micro-batches)    │
│ AI Worker(s) (uv)│◄──┼──────────────────────────────────┘                    │
│ 1..4 processes   │   │                                                       │
│  ├─ in-process   │   │  OTLP HTTP (:4318)   ┌───────────────────────┐        │
│  │  (sklearn /   │───┼─────────────────────►│ ClickStack Local      │◄── UI  │
│  │   treelite)   │   │  • Traces (sampled)  │ • OTel Collector:4318 │  :8080 │
│  └─ OR remote ───┼─┐ │  • Metrics (100%)    │ • ClickHouse    :8123 │        │
└──────────────────┘ │ │  • MITRE Logs (100%) └───────────▲───────────┘        │
                     │ └──────────────────────────────────┼────────────────────┘
                     ▼ POST /v1/infer + traceparent       │ SQL (:8123)
         ┌───────────────────────────┐         ┌──────────┴───────────┐
         │ Dynamic Batch Server (uv) │         │ Streamlit App (uv)   │
         │ :8095 (mini-Triton / .tl) │         │ :8501 (Before/After) │
         └───────────────────────────┘         └──────────────────────┘
```

---

## Prerequisites

- **Docker Desktop** (running)
- **[uv](https://docs.astral.sh/uv/)** (`>= 0.5`)
- Works natively on **Windows, macOS, and Linux** — no GPU or WSL2 required.

---

## Quick Start

### 1. Start Infrastructure (Redpanda + ClickStack)
```bash
docker compose up -d
```
Wait ~15–20 seconds for `lab5-redpanda` and `lab5-clickstack` to report `healthy`. Topics `secops.raw.1p`, `secops.raw.4p`, and `secops.alerts` are bootstrapped automatically.

*(Optional: start Redpanda Console on `:8081` via `docker compose --profile debug up -d`.)*

### 2. Sync Python Environment & Train Model
```bash
uv sync
uv run lab5-train
```
This trains `IsolationForest`, exports `models/iforest.joblib` + `models/iforest.tl` (Treelite), checks exact numerical equivalence (`max |Δ| ~ 1e-9`), and benchmarks CPU batching (`sklearn-single`, `sklearn-batch`, `treelite 1T`, `treelite auto`).

Launch the thin Streamlit companion app (`http://localhost:8501`):
```bash
uv run streamlit run app.py
```

### 3. Run Pipeline Stages (Worker + Optional Dynamic Batch Server)
```bash
# Stage 0: Naive 1-by-1 Baseline
uv run lab5-worker --engine sklearn-single --batch-size 1 --topic secops.raw.1p --run-id exp0_baseline

# Stage 1: In-Process Micro-Batching
uv run lab5-worker --engine sklearn-batch --batch-size 64 --topic secops.raw.1p --run-id exp1_batch

# Stage 2: Compiled Treelite C++ GTIL
uv run lab5-worker --engine treelite --batch-size 64 --topic secops.raw.1p --run-id exp2_treelite

# Stage 3: Decoupled Dynamic Batching Inference Server (2 terminals)
uv run lab5-server --max-batch-size 64 --max-wait-ms 15
uv run lab5-worker --engine remote --batch-size 16 --topic secops.raw.4p --workers 4 --run-id exp3_dynbatch

# Stage 4: Horizontal Scaling In-Process (4 partitions, 4 workers, 1 thread each)
uv run lab5-worker --engine treelite --batch-size 64 --topic secops.raw.4p --workers 4 --threads 1 --run-id exp4_scaled
```

### 4. Start Locust Load Generator
Interactive Web UI (`http://localhost:8089`):
```bash
uv run locust -f src/lab5/locustfile.py
```
Or scripted workload shape (`normal`, `burst`, `sustained`, `attack_surge`, `step`):
```powershell
# PowerShell
$env:LAB5_SHAPE="burst"
uv run locust -f src/lab5/locustfile.py --headless --run-time 45s --run-id exp0_baseline --target-topic secops.raw.1p
```

---

## Web Interfaces & Ports

| Service | URL | Purpose |
|---|---|---|
| **ClickStack UI** | `http://localhost:8080` | Live dashboards, 4-hop Trace Waterfall, SIEM alert search |
| **ClickStack Dashboard Import** | `http://localhost:8080/dashboards/import` | Import `dashboards/lab5_clickstack.json` in 1 click |
| **Locust Web UI** | `http://localhost:8089` | Live load generator (`Users`, `Spawn rate`, `run_id`, `target_topic`) |
| **Dynamic Batch Server** | `http://localhost:8095/health` | Mini-Triton dynamic batching stats (Stage 3) |
| **Streamlit Companion** | `http://localhost:8501` | Tab 1: Train & CPU Benchmark • Tab 2: Run Comparison & CSV Export |
| **Redpanda Pandaproxy** | `http://localhost:8082` | HTTP Kafka produce/consume proxy |
| **ClickHouse HTTP** | `http://localhost:8123` | Direct SQL analytics (`user=api`, `password=api`) |

---

## Exporting Results & Running Unit Tests

```bash
uv run lab5-export
uv sync --extra dev
uv run pytest -q
```

See [STUDENT_GUIDE.md](STUDENT_GUIDE.md) for the exact step-by-step experimental protocol, SLA challenge, analysis questions, and grading rubric.

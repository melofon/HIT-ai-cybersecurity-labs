# Lab 5 — High-Load ML Cybersecurity Testbed

## What This Laboratory Is About

This laboratory is a **hands-on load-testing and performance-engineering testbed** for an event-driven, AI-assisted cybersecurity pipeline.

Instead of focusing on training complex deep-learning models, this lab lets you **stress-test an ML detection pipeline under realistic and adversarial traffic**, observe where and why it breaks, and systematically apply **high-load ML infrastructure optimizations** (micro-batching, compiled tree runtimes, decoupled dynamic-batching model serving, horizontal consumer-group scaling, and trace sampling) — all on a standard **CPU-only laptop** (Windows, macOS, or Linux, with only 2 lightweight Docker containers).

The testbed mirrors a real-world **SOC / SIEM streaming analytics stand** composed of four core layers:

1. **Load & Telemetry Generator** (`Locust`) — simulates corporate workstations and compromised hosts streaming security events at controllable rates and burst shapes.
2. **Event Streaming Broker** (`Redpanda`) — decouples event ingestion from ML analysis, buffers traffic spikes, and partitions streams for parallel consumption.
3. **ML Analyzer & Model Serving Layer** (`AI Worker` + optional `Dynamic Batching Server`) — encodes features, scores anomalies with `IsolationForest` (`sklearn` or compiled `Treelite`), and enriches detections with **MITRE ATT&CK** tactics and techniques.
4. **Observability & Benchmarking Stack** (`ClickStack` + thin `Streamlit` companion) — collects real-time **Metrics, Distributed Traces, and SIEM Alert Logs** via OpenTelemetry into ClickHouse, visualizes pipeline health live, and exports quantitative run comparisons for your lab report.

---

## System Components

| Component | Role in the Testbed | How It Runs | Port / Interface |
|---|---|---|---|
| **Locust** (`src/lab5/locustfile.py`) | **Load & Data Generator.** Simulates healthy endpoints (`NormalWorkstationUser`) and compromised hosts (`CompromisedHostUser`) sending synthetic Windows/login telemetry via HTTP POST. Controls the arrival rate, load shape, attack ratio and `run_id`. | Local Python (`uv run locust ...`) | Web UI: `http://localhost:8089` |
| **Redpanda** (`compose.yml`) | **Streaming Message Broker.** Kafka-compatible queue. Locust writes over HTTP (`Pandaproxy`), workers read over the native Kafka protocol as a consumer group. Buffers bursts and provides 1-partition (`secops.raw.1p`) and 4-partition (`secops.raw.4p`) topics. | Docker container (`lab5-redpanda`) | HTTP Proxy: `:8082`<br>Kafka API: `:9092`<br>*(Optional Console: `:8081`)* |
| **AI Worker(s)** (`src/lab5/worker.py`) | **Stream Analyzer & Detector.** Consumes event batches from Redpanda, runs feature encoding + anomaly scoring (`sklearn-single`, `sklearn-batch`, `treelite`, or `remote`), maps anomalies to MITRE ATT&CK, computes queue/processing latency, utilization, and lag, and emits OpenTelemetry signals. | Local Python (`uv run lab5-worker ...`), 1 to N parallel processes | Terminal CLI |
| **Dynamic Batching Server** (`src/lab5/server.py`) | **Decoupled Model Server ("Mini-Triton").** Optional serving component (Stage 5). Loads the compiled `Treelite` model once, receives concurrent HTTP inference requests from multiple workers, coalesces them into a single vectorized batch within `max_wait_ms`, and links its execution span into the distributed trace. | Local Python (`uv run lab5-server ...`) | HTTP API: `http://localhost:8095` (`/health`, `/v1/infer`) |
| **ClickStack Local** (`compose.yml`) | **Observability & SIEM Platform.** All-in-one OpenTelemetry Collector (`:4318`), ClickHouse analytical database (`:8123`), and HyperDX Web UI (`:8080`, no login required). Stores and visualizes live Metrics, end-to-end Trace Waterfalls, and searchable MITRE Alert Logs. | Docker container (`lab5-clickstack`) | Web UI: `http://localhost:8080`<br>OTLP HTTP: `:4318`<br>ClickHouse: `:8123` |
| **Streamlit Companion** (`app.py`) | **Before / After Bench Tool.** Used *before* streaming to train `IsolationForest`, export `Treelite` (`.tl`), and run offline CPU batch benchmarks; used *after* streaming to compare multiple `run_id`s from ClickHouse, check SLA pass/fail, and download comparison CSVs. | Local Python (`uv run streamlit run app.py`) | Web UI: `http://localhost:8501` |

---

## Overall Workflow

```text
  [1. Load Generation]            [2. Buffering & Partitioning]            [3. ML Analysis & Serving]
┌──────────────────────┐  HTTP   ┌─────────────────────────────┐  Kafka  ┌─────────────────────────────┐
│ Locust (:8089)       │ ──────► │ Redpanda (:8082 / :9092)    │ ──────► │ AI Worker(s) (1..N procs)   │
│ • NormalWorkstation  │  POST   │ • secops.raw.1p (1 part.)   │  poll   │ • Feature encoding (NumPy)  │
│ • CompromisedHost    │  +_meta │ • secops.raw.4p (4 parts.)  │  batch  │ • Anomaly scoring:          │
│ • Load Shapes / UI   │         │                             │         │   - sklearn-single / batch  │
└──────────┬───────────┘         └─────────────────────────────┘         │   - treelite (C++ CPU)      │
           │                                                             │   - OR remote (:8095) ──┐   │
           │ OTLP HTTP (:4318)                                           └────────────┬────────────┘   │
           │ (Producer Spans & Counters)                                              │                ▼
           │                                                                          │    ┌───────────────────────┐
           │                                   OTLP HTTP (:4318)                      │    │ Dynamic Batch Server  │
           │                      (Consumer Spans, Histograms, Gauges, MITRE Logs)    │    │ :8095 (mini-Triton)   │
           ▼                                                                          ▼    └───────────┬───────────┘
┌──────────────────────────────────────────────────────────────────────────────────────────────────────┴───────────┐
│                                   [4. Observability & Post-Analysis]                                             │
│   ClickStack (:8080)  ◄── Live Dashboards, 3-Service Trace Waterfalls, SIEM Alert Search                         │
│   ClickHouse (:8123)  ──► Streamlit Companion (:8501) & `lab5-export` (Run Comparison, SLA Check, CSV Export)    │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

### Typical Experiment Lifecycle
1. **Prepare (`Before`):** Start Docker infrastructure (`Redpanda` + `ClickStack`), sync the local `uv` environment, train the model, and import `dashboards/lab5_clickstack.json` into ClickStack.
2. **Configure Pipeline:** Start the AI Worker(s) with a chosen configuration (`--engine`, `--batch-size`, `--topic`, `--workers`, `--threads`, `--run-id`), plus `lab5-server` when testing decoupled dynamic batching.
3. **Generate Load (`During`):** Launch Locust (`:8089` Web UI, by hand or with a scripted `--shape`) targeting the same topic and `run_id`. Watch Locust ingestion stats alongside live ClickStack dashboards (`:8080`).
4. **Analyze & Report (`After`):** Inspect Trace Waterfalls and MITRE alert logs in ClickStack, compare all `run_id`s in Streamlit Tab 2 (`:8501`) or via `uv run lab5-export`, and document your findings in your GitHub repository report.

---

## Documentation Map

Read the documentation in this order:

1. **[STUDENT_GUIDE.md](STUDENT_GUIDE.md)** — **Start here.** Setup, a guided exercise for every tool, reference experiments with expected results, **requirements for designing your own custom load experiment**, **GitHub submission instructions** (for `student-repositories.md`), report template, analysis questions, troubleshooting, and grading rubric.
2. **[THEORY.md](THEORY.md)** — **Core Concepts & Observability Reference.** Covers high-load systems theory (arrival/service rates, Little's Law, queue dynamics, latency decomposition, Amdahl's Law, batching vs serving), observability pillars (Metrics, Traces, Logs, sampling), **how every concept is implemented in Lab 5 and where to inspect it**, and **every knob for controlling load and pipeline tuning**.
3. **[dashboards/lab5_clickstack.json](dashboards/lab5_clickstack.json)** — Ready-to-import 6-tile ClickStack dashboard (`http://localhost:8080/dashboards/import`).

---

## Quick Start

### Prerequisites
- **Docker Desktop** (running)
- **[uv](https://docs.astral.sh/uv/)** (`>= 0.5`)

### 1. Start Docker Infrastructure (2 containers)
```bash
docker compose up -d
```
Wait ~15–20 seconds for `lab5-redpanda` and `lab5-clickstack` to become `healthy`. *(Optional: `docker compose --profile debug up -d` also starts Redpanda Console on `:8081`.)*

### 2. Install Local Dependencies & Train Model
```bash
uv sync
uv run lab5-train
```

### 3. Continue with the Guide
Open **[STUDENT_GUIDE.md](STUDENT_GUIDE.md)**, Part 1: it shows how to start the worker, Locust, the dashboard and Streamlit one by one.

### 4. Run the Tests (optional)
```bash
uv sync --extra dev
uv run pytest -q
```

# Lab 5 — Student Laboratory Guide
## High-Load ML Infrastructure: Batching, Compiled Runtimes & Model Serving

## Learning Objectives

After completing this laboratory, you will be able to:

1. Operate an event-driven ML security pipeline using **Redpanda (Pandaproxy HTTP)**, **Locust**, and **OpenTelemetry** on standard CPU hardware.
2. Diagnose pipeline overload in **ClickStack** using all three observability pillars: **Metrics**, **Distributed Traces**, and **Structured SIEM Alert Logs**.
3. Explain the **Async Blindspot**: why a load generator (Locust) reports low latency and 0% errors while downstream workers accumulate multi-second lag.
4. Decompose end-to-end latency into **queue waiting**, **preprocessing**, and **model inference**, and identify **Amdahl's Law** bottlenecks.
5. Compare **five architectural patterns** for high-load ML serving:
   - naive single-event execution,
   - in-process micro-batching,
   - compiled tree runtime (**Treelite C++ GTIL**),
   - **decoupled Dynamic Batching Inference Server** (mini-Triton pattern),
   - **horizontal consumer-group scaling** with CPU thread budgeting and trace sampling.

---

## Part 0 — Setup & Offline CPU Benchmark (Before Streaming)

1. Start Docker infrastructure (2 lightweight containers):
   ```bash
   docker compose up -d
   ```
2. Install local Python dependencies:
   ```bash
   uv sync
   ```
3. Launch the Streamlit companion app:
   ```bash
   uv run streamlit run app.py
   ```
4. Open `http://localhost:8501` → **Tab 1: Model & Batch Benchmark**:
   - Confirm in the sidebar that Redpanda (`:8082`), ClickStack (`:8080`), and ClickHouse (`:8123`) are **🟢 UP**.
   - Click **Train & Export to Treelite (.tl)** (`n_estimators = 250`).
   - Verify **Treelite vs sklearn max |Δ|** is `< 1e-6` (proving the portable `.tl` artifact produces identical anomaly scores).
   - Click **Run Offline CPU Benchmark** and compare `sklearn-single`, `sklearn-batch`, `treelite (1T)`, and `treelite (auto)` across batch sizes `1 → 1024`.

---

## Part 1 — Import the ClickStack Dashboard

1. Open `http://localhost:8080/dashboards/import` (no login required).
2. Upload **`dashboards/lab5_clickstack.json`**.
3. Confirm the 6 panels load:
   - Worker Throughput (EPS) by Run & Engine
   - Redpanda Consumer Lag (Backlog)
   - End-to-End Latency p95 (ms)
   - Queue Wait vs Inference Latency (ms)
   - Worker Utilization (%)
   - Detected Security Alerts by MITRE ATT&CK Tactic

---

## Part 2 — Five Controlled High-Load Experiments

Keep **Locust (`:8089`)** and **ClickStack (`:8080`)** open side by side.
For Stages 0–2, use the exact same **`burst`** profile (`25 → 200 → 25 EPS`, 45 s) on the 1-partition topic `secops.raw.1p`. For Stages 3–4, scale up to the **`attack_surge`** profile (`50 → 500 → 50 EPS`, 55 s) on the 4-partition topic `secops.raw.4p`.

> **Clean runs without manual cleanup:** You do not need to delete files or restart ClickStack between experiments — every run is isolated by its `run_id`.

### Stage 0 — Naive 1-by-1 Baseline (`exp0_baseline`)
Terminal 1 (Worker):
```bash
uv run lab5-worker --engine sklearn-single --batch-size 1 --topic secops.raw.1p --run-id exp0_baseline
```
Terminal 2 (Locust):
```powershell
$env:LAB5_SHAPE="burst"
uv run locust -f src/lab5/locustfile.py --headless --run-time 45s --run-id exp0_baseline --target-topic secops.raw.1p
```
Wait ~10 s after Locust stops to observe backlog growth/drain, then stop the worker (`Ctrl+C`).

### Stage 1 — In-Process Micro-Batching (`exp1_batch`)
Keep the exact same `sklearn` model, but switch to fast NumPy encoding + micro-batches of 64:
```bash
uv run lab5-worker --engine sklearn-batch --batch-size 64 --topic secops.raw.1p --run-id exp1_batch
```
Run the same `burst` profile with `--run-id exp1_batch`.

### Stage 2 — Compiled Runtime: Treelite C++ GTIL (`exp2_treelite`)
Keep `batch_size = 64` and swap Python `sklearn` tree traversal for compiled `Treelite`:
```bash
uv run lab5-worker --engine treelite --batch-size 64 --topic secops.raw.1p --run-id exp2_treelite
```
Run the same `burst` profile with `--run-id exp2_treelite`.

### Stage 3 — Decoupled Dynamic Batching Inference Server (`exp3_dynbatch`)
Now decouple the model out of the workers into a central **Dynamic Batching Inference Server** (mini-Triton pattern) shared by 4 parallel workers on `secops.raw.4p`:

Terminal 1 (Inference Server — loads `iforest.tl` **once**):
```bash
uv run lab5-server --max-batch-size 64 --max-wait-ms 15
```
Terminal 2 (4 lightweight I/O workers calling `:8095`):
```bash
uv run lab5-worker --engine remote --batch-size 16 --topic secops.raw.4p --workers 4 --run-id exp3_dynbatch
```
Terminal 3 (Heavy `attack_surge` load on `secops.raw.4p`):
```powershell
$env:LAB5_SHAPE="attack_surge"
uv run locust -f src/lab5/locustfile.py --headless --run-time 55s --run-id exp3_dynbatch --target-topic secops.raw.4p --produce-batch 5
```
Check `http://localhost:8095/health` (or the Streamlit sidebar) to see how many worker requests were coalesced into dynamic batches!

### Stage 4 — Horizontal Scaling In-Process (`exp4_scaled`)
Compare Stage 3 (decoupled model server) against 4 in-process Treelite workers with **1 CPU thread per worker** (`--threads 1` to avoid CPU thread oversubscription):
```bash
uv run lab5-worker --engine treelite --batch-size 64 --topic secops.raw.4p --workers 4 --threads 1 --run-id exp4_scaled
```
Run the same `attack_surge` load on `secops.raw.4p` with `--run-id exp4_scaled`.

> **Optional Bonus (Observability Overhead):** Repeat Stage 4 with `--trace-sample-rate 1.0` vs `--trace-sample-rate 0.05` and compare span volume in ClickStack and worker CPU utilization.

---

## Part 3 — Inspect Distributed Traces & SIEM Alerts in ClickStack

In ClickStack (`http://localhost:8080`):
1. Open **Search → Traces** and inspect a **Stage 3 (`exp3_dynbatch`) Trace Waterfall**.
   - Confirm all 3 services appear in **one single trace**:
     `lab5-locust-producer` (`produce.security_event`) → `lab5-ai-worker` (`worker.process_batch`) → `lab5-inference-server` (`inference_server.dynamic_batch`).
   - Inspect span attributes on `inference_server.dynamic_batch`: `lab5.dynamic_batch_rows`, `lab5.requests_coalesced`, `lab5.batch_wait_ms`, `lab5.inference_ms`.
2. Open **Search → Logs**, filter `EventName = security.anomaly`, and inspect structured MITRE ATT&CK alerts (`mitre.tactic`, `mitre.technique`, `ml.anomaly_score`, `host.name`, `user.name`).

---

## Part 4 — Compare All Runs & Export CSV

1. Open **Streamlit (`http://localhost:8501`) → Tab 2: Run Comparison & SLA Export**.
2. Click **Refresh from ClickHouse** and select `exp0_baseline`, `exp1_batch`, `exp2_treelite`, `exp3_dynbatch`, and `exp4_scaled`.
3. Check the **SLA Target** (`p95 E2E Latency <= 350 ms`, `Max Consumer Lag <= 150 events`).
4. Click **Download Lab 5 Comparison CSV** (or run `uv run lab5-export`).

---

## Engineering Analysis Questions (Answer Using Measured Values)

1. **Async Blindspot:** During `exp0_baseline`, Locust reported 0% HTTP errors and low request latency, yet ClickStack showed `OVERLOADED` and multi-second E2E latency. Why can't Locust alone validate an asynchronous ML pipeline?
2. **Latency Decomposition:** In `exp0_baseline`, was E2E latency dominated by `mean_inference_ms` or `mean_queue_wait_ms`? How did both change in `exp1_batch` and `exp2_treelite`?
3. **Batching vs Runtime Compilation:** Which gave the bigger throughput jump on your machine — micro-batching (`exp0 → exp1`) or switching to Treelite (`exp1 → exp2`)? Cite both offline benchmark and live ClickStack numbers.
4. **Amdahl's Law:** Compare `preprocess_ms / (preprocess_ms + inference_ms)` between `sklearn-batch` and `treelite`. Once tree inference becomes sub-millisecond, what becomes the next bottleneck?
5. **In-Process vs Dynamic Batching Model Server (`exp3_dynbatch` vs `exp4_scaled`):**
   - What latency overhead did the HTTP hop + dynamic batching wait (`max_wait_ms`) add in `exp3_dynbatch`?
   - Despite that hop, why do production ML/DL systems (Triton, Ray Serve, vLLM) still use a decoupled Dynamic Batching server when models are large (e.g., 500 MB–10 GB) or share limited hardware?
6. **Partitioning & Thread Budgeting:** Why did Stages 3–4 require `secops.raw.4p` (4 partitions), and why did Stage 4 pass `--threads 1` when launching 4 parallel worker processes on a laptop CPU?
7. **Queue Dynamics:** For each experiment, state whether the Redpanda consumer lag grew unboundedly, stabilized, or drained to zero.
8. **Observability Under Load:** Why do high-load SOC pipelines keep **100% metrics** and **100% alert logs**, while sampling **distributed traces** (e.g., 5–10%)?

---

## Required Submission & Grading Rubric

Submit one ZIP archive `Lab5_<StudentID>.zip` containing:
- `Lab5_experiment_comparison.csv` (exported from Streamlit Tab 2 or `uv run lab5-export`)
- Screenshot 1: ClickStack dashboard (`:8080`) showing your compared runs
- Screenshot 2: ClickStack Trace Waterfall from `exp3_dynbatch` showing all 3 linked services (`locust → worker → inference-server`)
- `Lab5_report.pdf` (1–2 pages answering the 8 engineering questions with quantitative evidence)

| Criterion | Weight | What is Graded |
|---|---:|---|
| Reproducible CSV & Screenshots | 20% | All 5 `run_id`s present and consistent across CSV and ClickStack screenshots |
| Offline Benchmark & Equivalence | 15% | Verified Treelite score equivalence (`max |Δ|`) and batching/threading interpretation |
| Streaming Bottleneck & Queue Analysis | 25% | Accurate breakdown of `queue_wait_ms`, `preprocess_ms`, `inference_ms`, `lag`, `utilization` |
| Architecture Reasoning (Dynamic Batching, Amdahl, Async Blindspot, Scaling) | 30% | Quantitative, evidence-based answers to the 8 questions |
| Clarity & Presentation | 10% | Clear charts, correct units, concise engineering writing |

# Lab 5 — Student Guide
## High Load: Break It, See It, Fix It, Prove It

You will overload an ML detection pipeline, **see** the overload in observability tools, fix it step by step, and prove the effect with numbers.

You already know Python, Docker, `uv`, anomaly detection and security terms. You do **not** need any experience with Locust or observability tools: Part 1 teaches one concrete action in each of them.

| Part | What you do | Time |
|---|---|---|
| [0](#part-0--setup) | Start the testbed, train the model | 15 min |
| [1](#part-1--meet-the-tools) | **Meet the tools:** one short exercise per tool | 40 min |
| [2](#part-2--reference-experiments) | Six reference runs: break the pipeline, then fix it | 45 min |
| [3](#part-3--your-own-experiment) | Design your own experiment | 60+ min |
| [4](#part-4--collect-the-evidence) | Export the CSV, write `REPORT.md` | 60 min |

**Six terms you need now** (details are in [THEORY.md](THEORY.md)):

| Term | Meaning |
|---|---|
| **EPS** | Events per second |
| **Consumer lag** | Events that are already in the queue but not processed yet |
| **p95 latency** | 95 % of events were faster than this value |
| **Utilization** | Share of time a worker is busy; near 100 % means it cannot keep up |
| **SLA** | The promise we must keep. Here: **p95 end-to-end latency ≤ 1000 ms and lag ≤ 500 events** |
| **`run_id`** | The name of one experiment run. All tools use it to separate your runs |

---

## Part 0 — Setup

1. Start Docker Desktop, then run in the lab folder:
   ```bash
   docker compose up -d
   docker compose ps
   ```
   **Expected:** `lab5-redpanda` and `lab5-clickstack` are `healthy` (this takes about 30 s after the images are downloaded).
2. Install the dependencies and train the model:
   ```bash
   uv sync
   uv run lab5-train
   ```
   **Expected:** `Test F1=1.0000` and a benchmark table. F1 is perfect because the data is synthetic. Detection quality is not the topic of this lab, speed is.
3. Start the companion app and leave it running:
   ```bash
   uv run streamlit run app.py
   ```
   Open `http://localhost:8501`. **Expected:** Redpanda, ClickStack and ClickHouse are 🟢 in the sidebar. Locust and Dynamic Batch Server are ⚪ for now.

**If something fails**, see [Troubleshooting](#troubleshooting).

---

## Part 1 — Meet the Tools

| Tool | Question it answers | Address |
|---|---|---|
| **Locust** | How much load do I send, and is it accepted? | `http://localhost:8089` |
| **ClickStack → Dashboards** (metrics) | Is the pipeline healthy *right now*? | `http://localhost:8080` |
| **ClickStack → Search → Logs** | *Which* attacks were detected? | `http://localhost:8080` |
| **ClickStack → Search → Traces** | *Where* did one event spend its time? | `http://localhost:8080` |
| **Streamlit** | Which of my runs was better? | `http://localhost:8501` |

Write the answers to the ✍️ questions in your report (section "Tools warm-up").

### 1.1 Streamlit — offline benchmark

1. Open `http://localhost:8501`, tab **1. Model & Batch Benchmark (Before)**.
2. Click **⏱️ Run Offline CPU Benchmark** and wait about 30 s.

![Streamlit benchmark](docs/images/streamlit_benchmark.png)

**What you see:** on the left, throughput of each engine for different batch sizes. On the right, the share of time spent on preparing features and on the model itself.

✍️ *How many events per second can `sklearn-single` (batch 1) and `treelite (1T)` (batch 64) process on your machine?*

### 1.2 Locust — generate load

Locust simulates many clients at once. One Locust **user** here is one workstation that sends about 5 requests per second.

1. Start a worker in a new terminal. It reads events from the queue and scores them:
   ```bash
   uv run lab5-worker --engine treelite --batch-size 64 --threads 1 --run-id warmup
   ```
   **Expected:** `>>> 1 worker(s) READY - start Locust now with --run-id warmup`
2. Start Locust in another terminal:
   ```bash
   uv run locust -f src/lab5/locustfile.py
   ```
3. Open `http://localhost:8089` and fill in the form:
   - **Number of users** = `5`, **Ramp up** = `5`
   - open **Custom parameters** and set **Run Id** = `warmup`

   ![Locust start form](docs/images/locust_start.png)
4. Click **START**, wait 20 s and look at the header: **RPS** is about 25 and **Failures** is 0 %.
5. Click **EDIT**, change the number of users to `40`, click **UPDATE**, wait 30 s.
6. Open the **CHARTS** tab.

   ![Locust charts](docs/images/locust_charts.png)
7. **Keep the load running** for the next exercise.

✍️ *What are the RPS and the 95th percentile with 5 users and with 40 users?*

> **RPS may stay below users × 5.** A user waits for the answer before it sends the next request, and the generator also needs CPU. Always report the **measured** RPS, not the planned one.

### 1.3 ClickStack dashboard — metrics

1. Open `http://localhost:8080/dashboards/import`. No login is needed.
2. Drop the file `dashboards/lab5_clickstack.json` on the page. All data sources are filled in automatically. Scroll down and click **Finish Import**.

   ![Dashboard import](docs/images/clickstack_import.png)
3. Click the **time range** at the top and choose **Last 15 minutes**, then click **Live** so that the charts refresh.
4. In the **run_id (charts)** filter, choose `warmup`.
5. Look at tile **1** (the two lines lie on each other: everything produced is processed) and tile **2** (lag stays near 0). This is what a **healthy** pipeline looks like.
6. Stop the load with **STOP** in Locust and watch tile 1 fall to zero. Then stop Locust and the worker with `Ctrl+C`.

Later you will open the dashboard from **Dashboards** in the left menu. Import it only once.

| Tile | Healthy | Overloaded |
|---|---|---|
| **1. Produced vs Processed** | Lines lie on each other | *Produced* is far above *Processed* |
| **2. Consumer Lag** | Near 0, or a short bump | Grows and does not come back |
| **3. End-to-End Latency p95** | Below 1000 ms | Thousands of ms |
| **4. Queue Wait vs Inference** | Both small | Queue wait is much larger than inference |
| **5. Worker Utilization** | Below 70 % | 90–100 % |
| **6. Security Alerts** | Counts per MITRE technique | Alerts still appear, but too late |

✍️ *What was the highest utilization (tile 5) during the warm-up?*

### 1.4 ClickStack Logs — find an attack

1. Click **Search** in the left menu. The source selector at the top left must show **Logs**.
2. Choose the time range **Last 15 minutes**.
3. Paste this into the search field (language **Lucene**) and click **Run**:
   ```text
   EventName:"security.anomaly" LogAttributes.lab5.run_id:"warmup"
   ```
   Each result is one alert raised by the model.
4. Click any row. The panel on the right shows all fields of the alert.

   ![Alert details](docs/images/clickstack_log_detail.png)
5. Add a condition to find only brute-force attacks:
   ```text
   EventName:"security.anomaly" LogAttributes.lab5.run_id:"warmup" LogAttributes.mitre.technique:"T1110:BruteForce"
   ```

✍️ *Pick one alert: which host, user, MITRE technique and anomaly score does it have?*

### 1.5 ClickStack Traces — follow one event

A **trace** is the path of one request through all services. Each bar is a **span**: one operation with a start and a duration.

1. In **Search**, change the source from **Logs** to **Traces**.
2. Paste and run:
   ```text
   ServiceName:"lab5-locust-producer" SpanAttributes.lab5.run_id:"warmup"
   ```
3. Click a row. You see a **waterfall**: `lab5-locust-producer` sent the event, `lab5-ai-worker` processed it, and the security alerts are attached below.
   If a trace has only one span, choose another row: the worker continues one trace per batch.
4. Click the `worker.process_batch` bar and find `lab5.batch_size` and `lab5.inference_ms` under **Span Attributes**.

The gap between the end of the producer span and the start of the worker span is the **time in the queue**. Remember it: in an overloaded system this gap explodes.

The screenshot shows a trace of Stage 5, which has three services:

![Trace waterfall](docs/images/clickstack_trace_waterfall.png)

✍️ *How long was the event in the queue, and how long did the worker process the batch?*

### 1.6 Streamlit — compare runs

1. Open tab **2. Run Comparison & SLA Export (After)** and click **🔄 Refresh from ClickHouse**.
2. Find `warmup` in the table. `sla_status` shows whether the run kept the SLA.

You will use this table after every stage.

![Run comparison](docs/images/streamlit_compare.png)

*(The screenshot shows the runs of Part 2.)*

✍️ *Is the SLA status of `warmup` PASS or FAIL? Which number decides it?*

---

## Part 2 — Reference Experiments

### How to run every stage

1. Start the **worker** (terminal 1) and wait for `>>> ... READY - start Locust now`.
2. Start **Locust** (terminal 2) with the **same `--run-id`**. The commands below start the load automatically and stop about 15 s after it ends. You can watch it on `http://localhost:8089`.
3. Watch the **dashboard** with the **run_id (charts)** filter set to the current run.
4. When Locust has exited, stop the worker with `Ctrl+C`. It prints `Stopped cleanly`.

> **Repeating a run?** Use a new name, for example `exp1_batch_v2`. Two runs with the same `run_id` are added together in the tables.
> Close other heavy programs, and do not run two stages at the same time.

### Stage 0 — Naive baseline: one event at a time

```bash
# Terminal 1
uv run lab5-worker --engine sklearn-single --batch-size 1 --topic secops.raw.1p --run-id exp0_baseline
# Terminal 2
uv run locust -f src/lab5/locustfile.py --shape burst --target-topic secops.raw.1p --run-id exp0_baseline --autostart --autoquit 15
```
The `burst` shape: 5 users for 10 s, 40 users for 15 s, 5 users for 20 s.

**Look at:** Locust **Failures** first, then tiles **1**, **2** and **5**.

**You should see:** Locust reports 0 % failures and a normal response time, as if everything were fine. The dashboard shows the truth: *Processed* is far below *Produced*, lag grows to thousands and utilization is close to 100 %. **This is what high load looks like.**

![Dashboard during the baseline](docs/images/clickstack_dashboard.png)

📸 Take this screenshot of **your** dashboard for the report.

### Stage 1 — Micro-batching

**One change:** the same model scores up to 64 events per call.
```bash
# Terminal 1
uv run lab5-worker --engine sklearn-batch --batch-size 64 --topic secops.raw.1p --run-id exp1_batch
# Terminal 2
uv run locust -f src/lab5/locustfile.py --shape burst --target-topic secops.raw.1p --run-id exp1_batch --autostart --autoquit 15
```
**Look at:** tiles **1** and **2**. **You should see:** the lines in tile 1 meet again, and the lag disappears.

### Stage 2 — Compiled model (Treelite)

**One change:** the same trees are executed by a C++ engine.
```bash
# Terminal 1
uv run lab5-worker --engine treelite --batch-size 64 --threads 1 --topic secops.raw.1p --run-id exp2_treelite
# Terminal 2
uv run locust -f src/lab5/locustfile.py --shape burst --target-topic secops.raw.1p --run-id exp2_treelite --autostart --autoquit 15
```
**Look at:** tile **5**. **You should see:** latency is similar to Stage 1, but utilization is several times lower. The gain is spare capacity.

### A new bottleneck for Stages 3 and 4

The model is now fast, so we add another real-life cost: every event needs a **threat-intelligence lookup** in an external service. It is simulated with `--enrich-ms 2`: the worker *waits* 2 ms per event without using the CPU. One worker can therefore never process more than 500 EPS.

The load is heavier too: the `attack_surge` shape (40 users for 30 s) with `--produce-batch 5` (5 events per request). The topic is `secops.raw.4p`: it has 4 partitions, so up to 4 workers can share the work.

### Stage 3 — One worker is not enough

```bash
# Terminal 1
uv run lab5-worker --engine treelite --batch-size 16 --threads 1 --enrich-ms 2 --topic secops.raw.4p --workers 1 --run-id exp3_one_worker
# Terminal 2
uv run locust -f src/lab5/locustfile.py --shape attack_surge --produce-batch 5 --target-topic secops.raw.4p --run-id exp3_one_worker --autostart --autoquit 15
```
**Look at:** tiles **2** and **4**. **You should see:** a lag of thousands of events again, even though inference is fast. The time is lost in the queue.

### Stage 4 — Horizontal scaling

**One change:** `--workers 4`.
```bash
# Terminal 1
uv run lab5-worker --engine treelite --batch-size 16 --threads 1 --enrich-ms 2 --topic secops.raw.4p --workers 4 --run-id exp4_scaled
# Terminal 2
uv run locust -f src/lab5/locustfile.py --shape attack_surge --produce-batch 5 --target-topic secops.raw.4p --run-id exp4_scaled --autostart --autoquit 15
```
**Look at:** tiles **1**, **2** and **3**. **You should see:** the same load is now processed in time.

### Stage 5 — Shared model server with dynamic batching

**One change compared with Stage 4:** the workers no longer load the model. They send features to one shared server, which merges requests from several workers into one batch. This is the idea behind NVIDIA Triton.
```bash
# Terminal 1 - wait for READY
uv run lab5-server --max-batch-size 64 --max-wait-ms 15 --threads 1
# Terminal 2
uv run lab5-worker --engine remote --batch-size 16 --enrich-ms 2 --topic secops.raw.4p --workers 4 --run-id exp5_dynbatch
# Terminal 3
uv run locust -f src/lab5/locustfile.py --shape attack_surge --produce-batch 5 --target-topic secops.raw.4p --run-id exp5_dynbatch --autostart --autoquit 15
```
**Look at:**
1. `http://localhost:8095/health` **before you stop the server**: write down `total_requests` and `total_batches`. Fewer batches than requests means that requests were merged.
2. **Search → Traces** with `ServiceName:"lab5-locust-producer" SpanAttributes.lab5.run_id:"exp5_dynbatch"`. Open a trace with all three services.

**You should see:** far less lag than with one worker, but inference takes longer than in Stage 4 because of the HTTP call and the wait for a batch. For our tiny model the server does not pay off. Question 5 asks when it would.

📸 Take a screenshot of the 3-service waterfall.

### Compare with a reference machine

Measured on an old 4-core laptop. **Your numbers will differ. The order of magnitude and the PASS/FAIL pattern should be similar.**

| `run_id` | SLA | Peak EPS | Max lag | Max utilization, % | p95 E2E, ms |
|---|---|---:|---:|---:|---:|
| `exp0_baseline` | FAIL | 12 | 3,048 | 99 | 49,042 |
| `exp1_batch` | PASS | 172 | 44 | 84 | 350 |
| `exp2_treelite` | PASS | 186 | 14 | 10 | 147 |
| `exp3_one_worker` | FAIL | 412 | 20,767 | 97 | 41,571 |
| `exp4_scaled` | PASS | 938 | 296 | 74 | 734 |
| `exp5_dynbatch` | FAIL (varies) | 773 | 534 | 85 | 1,886 |

A faster machine lets Locust send more events, so EPS and the lag of Stage 3 may be higher. Stage 5 varies from run to run: on this laptop it passed the SLA in one series and missed it in another. On a slow machine Stage 4 may miss it too. Both are valid results: report what you measured and explain it.

---

## Part 3 — Your Own Experiment

Answer **one question of your own** with a before/after measurement.

### Rules of a good load experiment
1. **Hypothesis first.** "If I change X, then Y will improve by about Z, because …"
2. **Change one thing at a time.** Otherwise you cannot say what helped.
3. **Use the same load** for *before* and *after* (same shape, same `--produce-batch`).
4. **Repeat each run at least twice** (`custom_before_1`, `custom_before_2`, …): load tests are noisy.
5. **Measure, then explain** with at least two signals, for example lag *and* utilization.

### Example
> **Question:** how many workers do I need for the attack surge?
> **Hypothesis:** one worker handles at most 500 EPS because of the 2 ms lookup. The surge peaks at about 900 EPS, so 2 workers (1000 EPS) are just enough.
> **Runs:** the command of Stage 4 with `--workers 2` (`custom_w2`) and `--workers 3` (`custom_w3`).
> **Evidence:** lag in tile 2, `p95_e2e_ms` and `sla_status` in the CSV.
> **Conclusion:** confirmed or rejected, with numbers.

### Choose a topic (or propose your own)

| Topic | What to change | What to watch |
|---|---|---|
| **Find the saturation point** | `--shape step` (10 → 25 → 50 → 80 users) with one engine, then tune until the lag disappears | Tiles 1, 2 |
| **Two attack waves** | Add your own shape to `_SHAPE_SCHEDULES` in `src/lab5/locustfile.py` | Does the lag reach 0 before wave 2? |
| **Attack flood** | `weight` of `NormalWorkstationUser` / `CompromisedHostUser` (7:3 → 2:8) in `src/lab5/locustfile.py` | Tile 6, worker utilization |
| **Batching trade-off** | `lab5-server --max-wait-ms 5` vs `40` | `avg_dynamic_batch_rows` in `/health`, `mean_inference_ms` |
| **Price of observability** | `--trace-sample-rate 1.0` vs `0.05` in **Locust** (its sampled events also create worker traces) | Number of results in Traces, `max_util_pct` |

### Template for the report
```markdown
**Question:**
**Hypothesis (with a reason):**
**Load (exact Locust command or code change):**
**Before (exact worker command, run_ids, EPS / lag / p95 / utilization):**
**Change:**
**After (run_ids and the same metrics):**
**Conclusion: confirmed or rejected, and why:**
```

---

## Part 4 — Collect the Evidence

1. Export the CSV:
   ```bash
   uv run lab5-export
   ```
   It writes `exports/lab5_comparison.csv` with all runs. To export only some runs, repeat `-r`: `uv run lab5-export -r exp0_baseline -r exp1_batch`.
2. Check that you have the screenshots: the dashboard of `exp0_baseline`, the 3-service trace of `exp5_dynbatch`, and the dashboard of your own experiment.
3. Write `REPORT.md`.

**Useful CSV columns:**

| Column | Meaning |
|---|---|
| `produced_events`, `processed_events` | Sent by Locust / scored by workers. ±1–2 % is normal: requests that were cut off when the load stopped are not counted as sent |
| `avg_throughput_eps`, `peak_throughput_eps` | Sum over all workers |
| `max_consumer_lag` | Largest backlog, sum over all partitions |
| `mean_queue_wait_ms`, `mean_preprocess_ms`, `mean_inference_ms`, `mean_enrich_ms` | Where the time goes, per event |
| `p95_e2e_ms` | Latency used for the SLA |
| `peak_health` | Worst 2-second reading of any single worker. A run can be `PASS` and still have a short `OVERLOADED` moment |

---

## Analysis Questions (answer in `REPORT.md` with your numbers)

1. **Async blind spot.** In `exp0_baseline`, Locust reported 0 % failures while the pipeline was overloaded. Why can't the load generator alone validate an asynchronous pipeline?
2. **Little's Law.** For `exp0_baseline`, compare `max_consumer_lag / avg_throughput_eps` (in seconds) with the observed latency in tile 3. Are they of the same order? Was the latency dominated by queue wait or by inference?
3. **Batching vs compilation.** Which step reduced `mean_inference_ms` more: `exp0 → exp1` or `exp1 → exp2`? Use the streaming data and the offline benchmark.
4. **Amdahl's Law.** Take `treelite (auto)` with batch 64 from the offline benchmark. What share of the time is preprocessing? How much faster could the whole batch get if inference took zero time? What is the bottleneck in `exp3_one_worker`, and would a faster model help there?
5. **Model server.** How much higher is `mean_inference_ms` in `exp5_dynbatch` than in `exp4_scaled`, and why? When is a separate model server still the right choice?
6. **Partitions and threads.** What would happen with `--workers 4` on `secops.raw.1p`? Why do we use `--threads 1` with several workers?
7. **Your experiment.** What surprised you most? What would you change first if the traffic grew another 10 times?

---

## Troubleshooting

| Symptom | What to do |
|---|---|
| `docker compose up` fails with "port is already allocated" | Another program uses port 8080, 8082, 8123, 4317, 4318, 9092 or 9644. Stop it (`docker ps` shows other containers) |
| `uv sync` fails with `invalid peer certificate` | Your network inspects TLS. Use the system certificates: `uv sync --native-tls` |
| Page on `http://localhost:…` does not load although the service is up | Use `http://127.0.0.1:…` instead |
| Worker prints `ignoring events tagged run_id=…` | `--run-id` in Locust and in the worker are different |
| Only Locust spans appear for a custom run | Start the worker with the same topic and `--run-id` as Locust. Wait for `READY`, then generate fresh load. New default consumer groups skip earlier messages. Only detected anomalies produce alert logs. |
| Locust opens in the browser but Streamlit shows Stopped | Set `LOCUST_UI_URL` to the working browser URL in `.env` and restart Streamlit. On Windows, try `http://localhost:8089` for IPv6 support. |
| `Model artifacts not found` | Run `uv run lab5-train` |
| `No answer from the inference server` | Start `lab5-server` first and wait for `READY` |
| Locust: "address already in use" | An old Locust is still running. Stop it with `Ctrl+C` |
| The dashboard is empty | Check the time range (**Last 15 minutes**) and clear the `run_id` filter |
| Search returns 0 results | Check the source (**Logs** or **Traces**), the time range and the quotes in the query |
| Start again from zero (deletes **all** measurements) | `docker compose down -v`, then `docker compose up -d` |

---

## GitHub Submission Requirements

All laboratory assignments in this course are graded **directly from your GitHub repository** listed in [`student-repositories.md`](../../student-repositories.md).

Create a `lab5/` (or `labs/lab5/`) directory in your repository containing:

```text
your-repo/
└── lab5/
    ├── REPORT.md                     # PRIMARY GRADED ARTIFACT (your experiment report)
    ├── exports/
    │   └── lab5_comparison.csv       # Exported metrics table for all your runs
    ├── report_assets/
    │   ├── clickstack_dashboard.png  # Dashboard of exp0_baseline (overload)
    │   ├── trace_waterfall.png       # 3-service Trace Waterfall (exp5_dynbatch)
    │   ├── custom_experiment.png     # Dashboard of your own experiment
    │   └── streamlit_summary.png     # (Optional) Offline benchmark / comparison chart
    ├── compose.yml                   # Copied Lab 5 project files
    ├── pyproject.toml
    ├── app.py
    ├── dashboards/
    └── src/lab5/                     # Including any custom edits to locustfile.py / events.py!
```

> **Note:** Do **not** commit `.venv/`, `models/*.joblib`, or `.env` (already excluded by `.gitignore`). `exports/lab5_comparison.csv` **is** included: check with `git status` that it is committed. Make sure your repository link in `student-repositories.md` is up to date and public so the instructor can review `REPORT.md`, your CSV, screenshots, and any custom code changes.

### `REPORT.md` Outline
1. **Environment** (OS, CPU model and cores, RAM).
2. **Tools warm-up** (answers to the ✍️ questions of Part 1).
3. **Reference experiments** (table from `lab5_comparison.csv`, screenshots, one or two sentences per stage: what changed and why).
4. **Own experiment** (filled-in template from Part 3, before/after table, screenshot).
5. **Answers to the 7 analysis questions.**

---

## Grading Rubric

| Criterion | Weight | What Is Graded in Your GitHub Repository |
|---|---:|---|
| **Report Quality & Completeness (`REPORT.md`)** | 25% | Clear structure, hardware context, tables, embedded screenshots, reproducible commands |
| **Reference Progression & Evidence (`exp0`–`exp5` + CSV)** | 20% | Consistent `run_id`s across `lab5_comparison.csv`, ClickStack screenshots, and report text |
| **Custom Load & Tuning Experiment** | 25% | Thoughtful custom workload/config (or code customization), clear before/after tuning measurements, and causal explanation of effects |
| **Quantitative Systems Analysis (Questions 1–7)** | 20% | Evidence-based reasoning on Little's Law, Async Blindspot, Amdahl's Law, Dynamic Batching vs In-Process, and Partitioning/Threads |
| **Repository Hygiene & Code Reproducibility** | 10% | Clean Lab 5 copy + custom code committed, no `.venv`/junk committed, accessible via `student-repositories.md` |

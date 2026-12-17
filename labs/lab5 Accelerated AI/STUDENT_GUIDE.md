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

**Seven terms you need now** (details are in [THEORY.md](THEORY.md)):

| Term | Meaning |
|---|---|
| **RPS** | HTTP requests per second. One request can carry several events. |
| **EPS** | Events per second. Estimate arrival EPS as successful RPS × Produce Batch. |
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
   Look for `Test F1` and a benchmark table. Synthetic examples can give an F1 close to 1. A high offline score does not tell you how many alerts will arrive on time under load.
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
| **Locust** | How much load do I send, and is it accepted? | `http://127.0.0.1:8089` |
| **ClickStack → Dashboards** (metrics) | Is the pipeline healthy *right now*? | `http://localhost:8080` |
| **ClickStack → Search → Logs** | *Which* attacks were detected? | `http://localhost:8080` |
| **ClickStack → Search → Traces** | *Where* did one event spend its time? | `http://localhost:8080` |
| **Streamlit** | Which of my runs was better? | `http://localhost:8501` |

Write the answers to the ✍️ questions in your report (section "Tools warm-up").

### 1.1 Streamlit — offline benchmark

1. Open `http://localhost:8501`, tab **1. Model & Batch Benchmark (Before)**.
2. Click **⏱️ Run Offline CPU Benchmark** and wait for both charts. Keep Locust idle during this measurement.

![Streamlit benchmark](docs/images/streamlit_benchmark.png)

**What you see:** on the left, throughput of each engine for different batch sizes. On the right, the share of time spent on preparing features and on the model itself.

✍️ *How many events per second can `sklearn-single` (batch 1) and `treelite (1T)` (batch 64) process on your machine?*

### 1.2 Locust — generate load

> **Locust starts and stops the ML workers automatically.** Click **Start** to launch the workers and begin traffic once they are ready. **Stop** or the end of a timed test stops traffic, allows the queue to drain and shuts down the workers. For the `remote` engine, Locust also manages the model server. No separate worker or server terminal is needed.

Locust simulates many clients at once. One Locust **user** here is one workstation that sends about 5 requests per second.

Before starting, read [src/lab5/locustfile.py](src/lab5/locustfile.py). Find the two user classes, the POST to Pandaproxy and the stages in `_SHAPE_SCHEDULES`. Follow one event into [src/lab5/worker.py](src/lab5/worker.py). This ML consumer reads Kafka batches, calls [the anomaly scorer](src/lab5/engines.py), records queue time and inference time, and commits offsets after processing.

1. In a new terminal, start Locust once for the whole lab.
   ```bash
   uv run locust -f src/lab5/locustfile.py --web-host 127.0.0.1
   ```
2. Open [Locust](http://127.0.0.1:8089). If you see the previous results, click **NEW**. Set **Number of users** and **Ramp up** to `5`. Under **Advanced options**, leave **Run time** empty and keep the local Pandaproxy host.
3. Expand **Custom parameters**. Scroll down to **Run Id** and **Shape**. Set **Run Id** to `warmup`, **Shape** to `manual`, **Engine** to `treelite`, **Batch Size** to `64` and **Threads** to `1`. Keep the other defaults.

   <details><summary>View the complete warm-up form</summary>

   ![Locust warm-up settings](docs/images/locust_start.png)

   </details>

4. Click **START**, wait for `READY` in the Locust terminal, then wait 20 s and look at the header: **RPS** is about 25 and **Failures** is 0 %.
5. Click **EDIT**, change the number of users to `40`, click **UPDATE**, wait 30 s.
6. Open the **CHARTS** tab.

   ![Locust charts](docs/images/locust_charts.png)
7. **Keep the load running** for the next exercise.

✍️ *What are the RPS and HTTP p95 with 5 users and with 40 users? Why can the end-to-end p95 in ClickStack be higher?*

> **RPS may stay below users × 5.** A user waits for the answer before it sends the next request, and the generator also needs CPU. Always report the **measured** RPS, not the planned one.

### 1.3 ClickStack dashboard — metrics

1. If you already imported **Lab 5 / SOC under load**, open it under **Dashboards** and skip to step 3. Otherwise open `http://localhost:8080/dashboards/import`. No login is needed.
2. Drop the file `dashboards/lab5_clickstack.json` on the page. Verify the three source mappings. **Metrics** supplies the load charts, **Logs** supplies alerts and **Traces** supplies span durations. Scroll down and click **Finish Import**.

   ![Dashboard import](docs/images/clickstack_import.png)
3. Click the **time range** at the top and choose **Last 15 minutes**, then click **Live** so that the charts refresh.
4. Select `warmup` in **run_id (charts)**, **run_id (alerts)** and **run_id (traces)**. Each source has its own attribute path. Leaving one filter blank mixes runs on those tiles.
   The top cards show p95, the busiest worker, logged alerts and distinct flagged hosts for the selected window. Use Streamlit for the full-run verdict.
5. Look at tile **1** (the two lines lie on each other: everything produced is processed) and tile **2** (lag stays near 0). This is what a **healthy** pipeline looks like.
6. Stop the load with **STOP** in Locust and watch tile 1 fall to zero. Watch the terminal for the drain time and `Stopped cleanly`. Leave Locust open for Part 2.

Open **Lab 5 / SOC under load** from **Dashboards** on subsequent visits. If your previous dashboard has six charts, import the updated JSON once.

| Tile | Healthy | Overloaded |
|---|---|---|
| **1. Produced vs Processed** | Lines lie on each other | *Produced* is far above *Processed* |
| **2. Consumer Lag** | Near 0, or a short bump | Grows and does not come back |
| **3. End-to-End Latency p95** | Below 1000 ms | Thousands of ms |
| **4. Queue Wait vs Inference** | Both small | Queue wait is much larger than inference |
| **5. Worker Utilization** | Below 70 % | 90–100 % |
| **6. Alert volume** | Tactics track incoming traffic | Alerts may peak after incoming traffic falls |
| **7–8. Technique mix and triage** | Review frequent techniques and flagged hosts | Check worst event latency for affected hosts |
| **9. Sampled operations** | Compare producer, worker and server durations | If spans stay short while p95 grows, inspect queue delay |

**Reading the charts.** Tile 1 counts events per displayed interval. Zoom in on the test and set **Granularity** to five seconds if available. Divide by the interval in seconds for approximate EPS. Tile 3 shows a moving view of the latency distribution. Compare busy time and CPU in tile 5. A worker waiting on threat intelligence can be fully occupied while using little CPU. CPU can exceed 100% with several threads.

✍️ *What was the highest utilization (tile 5) during the warm-up?*

### 1.4 ClickStack Logs — find an attack

1. Click **Search** in the left menu. The source selector at the top left must show **Logs**.
2. Choose the time range **Last 15 minutes**.
3. Paste this into the search field (language **Lucene**) and click **Run**:
   ```text
   EventName:"security.anomaly" LogAttributes.lab5.run_id:"warmup"
   ```
   Each result is one alert raised by the model. Compare `lab5.label` with the prediction. A flagged benign event is a false positive. ATT&CK tags are teaching heuristics, not proof of an intrusion. `lab5.late` marks an individual alert over 1,000 ms. The SLA applies to the p95 of all scored events.
   To recover the experiment settings, search for `EventName:"lab5.run.start" LogAttributes.lab5.run_id:"warmup"`.
4. Click any row. The panel on the right shows all fields of the alert.

   ![ClickStack alert showing event latency, synthetic label and ATT&CK technique](docs/images/clickstack_log_detail.png)

   In this example, the worker flagged an exfiltration event on `win-03`. It took 1,251.45 ms, so `lab5.late` is true. Compare this individual delay with the run verdict in section 1.6.
5. Add a condition to find only brute-force attacks:
   ```text
   EventName:"security.anomaly" LogAttributes.lab5.run_id:"warmup" LogAttributes.mitre.technique:"T1110:BruteForce"
   ```

Trace IDs appear on logs emitted in a sampled worker span. A batch may merge several producer requests, so the trace identifies the processing batch. Use `event.id` for a specific event.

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

Use the gap between spans as a visual clue. The worker measures **queue wait** from the producer timestamp to batch receipt, which also includes transport and batching. Compare it with the dashboard during overload.

The screenshot shows a trace of Stage 5, which has three services:

![Trace waterfall](docs/images/clickstack_trace_waterfall.png)

✍️ *How long was the event in the queue, and how long did the worker process the batch?*

### 1.6 Streamlit — compare runs

1. Open tab **2. Run Comparison & SLA Export (After)** and click **🔄 Refresh from ClickHouse**.
2. Select `warmup` in the run picker and find it in the table. `sla_status` shows whether the run kept the SLA.

3. Expand **Run settings and all measurements**. Check the engine, shape, topic and batch size. A Run Id is only a label. Reusing it can combine measurements from different runs.
4. Compare **Produced** and **Scored**, then inspect **Detection quality on scored events**. Under the charts, expand the MITRE section. Compare logged alerts, late alerts and duplicate rows.

The sidebar lists the course defaults. The limit fields let you try an alternative SLA. The `sla_status` column always uses the course thresholds.

![Run comparison](docs/images/streamlit_compare.png)

**Read the example carefully.** The screenshot shows the same demonstration run as the alert in section 1.4. Its p95 was 474.2 ms and peak lag was 42 events, so it passed even though some events took over one second. The operator used the label `exp0_baseline` with Treelite. For your Stage 0, select `sklearn-single` and use a fresh ID if that name already exists.

✍️ *Is the SLA status of `warmup` PASS or FAIL? Which number decides it?*

---

## Part 2 — Reference Experiments

### How to run every stage

1. Open **NEW** in the same Locust UI. Expand **Custom parameters** and enter one row of the table. Check every value, especially after a previous test. Use `secops.raw.1p` for **1p** and `secops.raw.4p` for **4p**.
2. Under **Advanced options**, leave **Run time** blank for a complete profile. A value such as `20s` cuts it short. Scheduled profiles supply their own users and ramp rates, so leave the standard fields at 5 and 5.
3. Click **Start** once. During startup, zero active users is normal. If the test stops before any requests, check **Exceptions** and the Locust terminal. [The launcher](src/lab5/pipeline.py) creates a fresh worker group at the end of the topic. The load clock starts after readiness. For `remote`, Locust also starts a local server on port 8095. Leave this port free.
4. Choose the same **Run Id** in all three ClickStack filters. Compare Locust **Statistics**, **Charts** and **Failures** with the dashboard during ramp up, peak and recovery. Record the peak lag and when it returns to zero.
5. The profile ends automatically. **Stop** ends traffic early. Wait for the terminal to report queue drain or timeout and worker shutdown before starting another test. Closing the browser tab alone leaves Locust running.

| Stage | Run Id | Shape | Target Topic | Produce Batch | Engine | Batch Size | Workers | Enrich Ms |
|---|---|---|---|---:|---|---:|---:|---:|
| 0 | exp0_baseline | burst | 1p | 1 | sklearn-single | 1 | 1 | 0 |
| 1 | exp1_batch | burst | 1p | 1 | sklearn-batch | 64 | 1 | 0 |
| 2 | exp2_treelite | burst | 1p | 1 | treelite | 64 | 1 | 0 |
| 3 | exp3_one_worker | attack_surge | 4p | 5 | treelite | 16 | 1 | 2 |
| 4 | exp4_scaled | attack_surge | 4p | 5 | treelite | 16 | 4 | 2 |
| 5 | exp5_dynbatch | attack_surge | 4p | 5 | remote | 16 | 4 | 2 |

### Course baseline for all six runs

Keep these settings constant. A run passes the course SLA when **p95 E2E ≤ 1,000 ms and peak lag ≤ 500 events**. The sidebar in Streamlit shows these defaults. Its alternative limits produce a separate what-if result. The CSV retains the original verdict.

| Field | Value | Interpretation |
|---|---:|---|
| Requests Per User | 5 | Target requests/s per user. Multiply measured successful RPS by **Produce Batch** to estimate incoming EPS. **Batch Size** limits events scored together by one consumer. |
| Attack Percent | 30 | Relative weight of compromised users. Small populations round to whole users. The surge increases volume while keeping this weight fixed. |
| Threads | 1 | Treelite CPU threads per worker or on the shared server. |
| Max Batch Size / Max Wait Ms | 64 / 15 | Only for remote scoring. The server combines requests from workers until the size or wait limit is reached. |
| Trace Sample Rate | 0.10 | Base sampling probability for producer and worker. The producer samples each POST equally. A worker continues the first available trace or samples an untraced batch independently. |
| Drain Seconds | 15 | Maximum recovery window after traffic stops. Zero skips it. At timeout a backlog can remain. The next group skips it. Record this when interpreting processed totals and p95. |

For a controlled comparison, change pipeline fields between tests. In **manual** mode use **Edit** to change users and ramp rate during a run. For a repeat, use a fresh ID such as `exp1_batch_v2` because ClickHouse aggregates matching IDs.

### Optional CLI

All settings are also available from the command line. For example, reproduce Stage 2 without a browser.

```bash
uv run locust -f src/lab5/locustfile.py --headless --run-id exp2_cli --shape burst --target-topic secops.raw.1p --engine treelite --batch-size 64 --threads 1
```

Locust manages the workers and the optional model server automatically in CLI mode too. Use `--shape manual -u 10 -r 2 -t 60s` for a timed manual run. Use `--autostart --autoquit 15` in place of `--headless` to watch a scripted run in the UI. See `uv run locust -f src/lab5/locustfile.py --help` for all flags.

### Stage 0 — Naive baseline: one event at a time

The `burst` shape: 5 users for 10 s, 40 users for 15 s, 5 users for 20 s.

**Look at:** Locust **Failures** first, then tiles **1**, **2** and **5**.

**Check for overload.** During the peak, produced events can outnumber processed events while HTTP failures stay at zero. Check whether lag grows and utilization approaches 100%. If your machine keeps up, report the measured rates and explain how you know.

[Open the SOC dashboard example](docs/images/soc_dashboard.jpg) · The example includes several runs. Filter yours to the baseline.

📸 Take this screenshot of **your** dashboard for the report.

### Stage 1 — Micro-batching

**One change:** the same model scores up to 64 events per call.
**Look at:** tiles **1** and **2**. **You should see:** the lines in tile 1 meet again, and the lag disappears.

### Stage 2 — Compiled model (Treelite)

**One change:** the same trees are executed by a C++ engine.
**Look at:** tile **5**. **You should see:** latency is similar to Stage 1, but utilization is several times lower. The gain is spare capacity.

### A new bottleneck for Stages 3 and 4

The model is now fast, so we add another real-life cost: every event needs a **threat-intelligence lookup** in an external service. It is simulated with `--enrich-ms 2`: the worker *waits* 2 ms per event without using the CPU. One worker can therefore never process more than 500 EPS.

The load is heavier too: the `attack_surge` shape (40 users for 30 s) with `--produce-batch 5` (5 events per request). The topic is `secops.raw.4p`: it has 4 partitions, so up to 4 workers can share the work.

### Stage 3 — One worker is not enough

**Look at:** tiles **2** and **4**. **You should see:** a lag of thousands of events again, even though inference is fast. The time is lost in the queue.

### Stage 4 — Horizontal scaling

**One change:** set **Workers** to `4`.
**Look at:** tiles **1**, **2** and **3**. Compare peak lag, p95 and the number of late alerts with Stage 3. Check whether four workers met both SLA limits.

### Stage 5 — Shared model server with dynamic batching

**One change compared with Stage 4:** the workers no longer load the model. They send features to one shared server, which merges requests from several workers into one batch. This is the idea behind NVIDIA Triton.
**Look at:**
1. `http://localhost:8095/health` **during the peak, before automatic shutdown**: write down `total_requests` and `total_batches`. Fewer batches than requests means that requests were merged.
2. **Search → Traces** with `ServiceName:"lab5-locust-producer" SpanAttributes.lab5.run_id:"exp5_dynbatch"`. Open a trace with all three services.

**You should see:** far less lag than with one worker, but inference takes longer than in Stage 4 because of the HTTP call and the wait for a batch. For our tiny model the server does not pay off. Question 5 asks when it would.

📸 Take a screenshot of the 3-service waterfall.

### Compare with a reference machine

Historical measurements from a four-core laptop used an earlier version that recorded mean latency per batch. The current version measures individual events and bounds the drain time. Use this table to discuss trends. Grade your own runs against the course SLA.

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
> **Runs:** Stage 4 settings with **Workers** set to `2` (`custom_w2`) and `3` (`custom_w3`).
> **Evidence:** lag in tile 2, `p95_e2e_ms` and `sla_status` in the CSV.
> **Conclusion:** confirmed or rejected, with numbers.

### Choose a topic (or propose your own)

| Topic | What to change | What to watch |
|---|---|---|
| **Find the saturation point** | **Shape** = `step` (10 → 25 → 50 → 80 users) with one engine, then tune until the lag disappears | Tiles 1, 2 |
| **Two attack waves** | Add your own shape to `_SHAPE_SCHEDULES` in `src/lab5/locustfile.py` | Does the lag reach 0 before wave 2? |
| **Attack flood** | **Attack Percent** (30 to 80) | Tile 6, worker utilization |
| **Batching trade-off** | **Max Wait Ms** = `5` vs `40` | `avg_dynamic_batch_rows` in `/health`, `mean_inference_ms` |
| **Price of observability** | **Trace Sample Rate** = `1.0` vs `0.05` in **Locust** (its sampled events also create worker traces) | Number of results in Traces, `max_util_pct` |

### Template for the report
```markdown
**Question:**
**Hypothesis (with a reason):**
**Load (Locust form values, CLI command or code change):**
**Before (pipeline settings, run_ids, EPS / lag / p95 / utilization):**
**Change:**
**After (run_ids and the same metrics):**
**Conclusion: confirmed or rejected, and why:**
```

---

## Part 4 — Collect the Evidence

1. In Streamlit, select the six reference runs and your custom experiments, then click **Download Lab 5 Comparison CSV**. Save the file as `exports/lab5_comparison.csv`. For the command-line equivalent, run
   ```bash
   uv run lab5-export
   ```
   It writes `exports/lab5_comparison.csv` with all runs. To export only some runs, repeat `-r`: `uv run lab5-export -r exp0_baseline -r exp1_batch`.
2. Check that you have the screenshots: the dashboard of `exp0_baseline`, the 3-service trace of `exp5_dynbatch`, and the dashboard of your own experiment.
3. Write `REPORT.md`.

**Useful CSV columns:**

| Column | Meaning |
|---|---|
| `produced_events`, `processed_events` | Sent by Locust / scored by workers. A final HTTP request may reach the broker after Locust stops counting. If processed is much lower, check lag and the drain timeout |
| `avg_throughput_eps`, `peak_throughput_eps` | Sum over all workers |
| `max_consumer_lag` | Peak of the four-second averages summed across workers |
| `mean_queue_wait_ms`, `mean_preprocess_ms`, `mean_inference_ms`, `mean_enrich_ms` | Where the time goes, per event |
| `p95_e2e_ms` | Latency used for the SLA |
| `peak_health` | Highest worker health level after four-second aggregation. Health thresholds and the course SLA measure different things. |
| `attacks_scored`, `true_positives`, `missed_attacks` | Synthetic attacks evaluated, flagged and missed by the model |
| `precision_pct`, `recall_pct` | Detection quality among scored events. Empty when the denominator or labels are missing. |
| `sla_status`, `what_if` | Course verdict and optional Streamlit verdict using your alternative limits |

---

### Security impact of overload

Compare the same workload before and after tuning. Check produced versus scored counts first. Of the injected attacks actually scored, **recall** is the percentage flagged. **Precision** is the percentage of alerts that correspond to injected attacks. Events still in the queue have no model verdict. Count late alerts separately and inspect one affected host in ClickStack. Compare the model alert counter to unique logged event IDs to detect export gaps. The Streamlit technique table shows duplicate log rows separately. A retry can deliver the same alert twice.

The comparison uses cumulative event histograms and the maximum of four-second lag averages summed across workers. Live charts use shorter slices of the experiment and may show different peaks. **NO DATA** means a required measurement is absent. Older runs used per-batch mean latency and lack label counters. Use fresh runs for comparisons.

## Analysis Questions (answer in `REPORT.md` with your numbers)

1. **Async blind spot.** Compare HTTP failures and p95 in Locust with queue depth and E2E p95 in Stage 0. How could ingestion succeed while detection falls behind?
2. **Little's Law.** Choose a relatively stable interval in the warm-up. Estimate mean queue delay in seconds from average lag divided by average scored EPS over that interval. Why would dividing peak lag by average throughput during a burst give a poor estimate of p95?
3. **Batching vs compilation.** Which step reduced `mean_inference_ms` more: `exp0 → exp1` or `exp1 → exp2`? Use the streaming data and the offline benchmark.
4. **Amdahl's Law.** Take `treelite (auto)` with batch 64 from the offline benchmark. What share of the time is preprocessing? How much faster could the whole batch get if inference took zero time? What is the bottleneck in `exp3_one_worker`, and would a faster model help there?
5. **Model server.** How did `mean_inference_ms` change from Stage 4 to Stage 5, and why? When is a separate model server still the right choice?
6. **Partitions and threads.** What would happen with `--workers 4` on `secops.raw.1p`? Why do we use `--threads 1` with several workers?
7. **Your experiment.** What surprised you most? What would you change first if the traffic grew another 10 times?

---

## Troubleshooting

| Symptom | What to do |
|---|---|
| `docker compose up` fails with "port is already allocated" | Another program uses port 8080, 8082, 8123, 4317, 4318, 9092 or 9644. Stop it (`docker ps` shows other containers) |
| `uv sync` fails with `invalid peer certificate` | Your network inspects TLS. Use the system certificates: `uv sync --native-tls` |
| Page on `http://localhost:…` does not load although the service is up | Use `http://127.0.0.1:…` instead |
| Worker prints `ignoring events tagged run_id=…` | Check for a second producer writing to this topic |
| Only Locust spans appear for a custom run | Check the Locust terminal and **Exceptions** tab for worker failures. New default consumer groups skip earlier messages. Only detected anomalies produce alert logs. |
| Locust opens in the browser but Streamlit shows Stopped | For the launch command in Part 1, set `LOCUST_UI_URL=http://127.0.0.1:8089` in `.env` and restart Streamlit. |
| `Model artifacts not found` | Run `uv run lab5-train` |
| `No answer from the inference server` | Check port 8095 and the server startup log in the Locust terminal |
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

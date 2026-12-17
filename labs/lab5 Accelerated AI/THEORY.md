# Lab 5 — Theory: High-Load ML Pipelines & Modern Observability

This document explains the **high-load systems terminology**, the **observability concepts**, **how each component is implemented and inspected in Lab 5**, and **how load and pipeline behavior are controlled** during experiments.

---

## 1. High-Load Systems Terminology

High load is a **systems property**, not necessarily a software bug. When incoming security telemetry approaches or exceeds a pipeline's processing capacity, architecture determines whether detection survives gracefully or collapses.

### 1.1 Fundamental Rates & Utilization

- **Arrival rate ($\lambda$)** counts incoming events per second (EPS). Locust measures HTTP requests per second (RPS). With five events per successful POST, 100 successful RPS corresponds to about 500 EPS.
- **Service Capacity / Rate ($\mu$):** The maximum sustained rate at which a pipeline stage (e.g., an ML worker) can process events per second.
- **Effective Throughput:** The actual rate of completed events leaving a stage. When $\lambda < \mu$, throughput tracks $\lambda$; when $\lambda > \mu$, throughput saturates at $\mu$ and excess events accumulate in the queue.
- **Offered load ($\rho = \lambda / \mu$)** can exceed 1. The worker measures **utilization** as the fraction of elapsed time spent processing batches, including blocking lookups. This fraction is capped at 100%.
  - **Nonlinear delay:** As $\rho \to 1$, queues become extremely sensitive to burstiness and variance. **Tail latency deteriorates well before CPU reaches 100%.**
  - In Lab 5 a worker reports `HIGH_LOAD` from `70%` utilization or a lag of `150`, and `OVERLOADED` from `90%` or a lag of `400`. These are practical **warning thresholds** (`compute_health_level` in `telemetry.py`), not physical laws.

### 1.2 Queue Dynamics, Backlog & Little's Law

- **Backlog / Consumer Lag ($L$):** The number of events already produced into the broker (Redpanda) that have not yet been processed and committed by the consumer group.
- **Little's Law:**
  $$L = \lambda \cdot W$$
  where $L$ is the average backlog in the queue, $\lambda$ is the effective throughput, and $W$ is the average waiting time.
  *Practical check in Lab 5:* For a stable queue over a sufficiently long interval, if your worker processes $\lambda = 50\text{ EPS}$ and the consumer lag sits at $L = 250$ events, the average queue waiting time will be approximately $W = 250 / 50 = 5\text{ seconds}$!
- **Three Diagnostic Backlog Trajectories:**
  1. **Draining / Flat near 0:** Healthy operation ($\lambda < \mu$); short bursts create a temporary bump that drains back to zero.
  2. **Stabilized / Elevated:** Pipeline is near saturation ($\lambda \approx \mu$); small spikes immediately push latency into seconds.
  3. **Unbounded Growth:** Sustained overload ($\lambda > \mu$); lag grows linearly over time until timeouts, memory pressure, or alert staleness render detection useless.

### 1.3 Workload Types & Attacker–Defender Asymmetry

- **Normal (Steady) Load:** $\lambda$ stays comfortably below $\mu$.
- **Burst:** $\lambda$ temporarily exceeds $\mu$ for a short window, then drops back below $\mu$. A message queue (Redpanda) absorbs the spike so ingestion stays fast while workers drain the backlog afterward.
- **Sustained Overload:** $\lambda > \mu$ continuously; queues cannot drain without scaling or speeding up processing.
- **Adversarial / Attack Surge:** Reflects **attacker–defender computational asymmetry** — an attacker can cheaply flood endpoints with noisy login/process events, forcing the defender's ML/SIEM pipeline to spend orders of magnitude more compute per event (and generating a flood of alert logs).

### 1.4 Latency Decomposition & Tail Latency

Mean latency hides problems. Under load, engineers inspect **percentiles** — **p50** (median), **p95**, and **p99** (**tail latency**) — and decompose **End-to-End (E2E) Latency** into its physical stages:

$$T_{\mathrm{E2E}} = (t_{\mathrm{received}} - t_{\mathrm{produced}}) + (t_{\mathrm{done}} - t_{\mathrm{received}})$$

- **Queue wait** includes HTTP ingestion, broker residence and batch collection up to receipt by the worker.
- **Worker time** includes decoding, feature encoding, inference, optional threat-intelligence lookup and local overhead. In `remote` mode the worker measures the entire server call, including network and dynamic batching. Adding server time again double-counts it.
- **Reading batch costs** requires care. Queue and E2E histograms contain one observation per event. The worker divides encoding, inference and lookup duration by batch size and records one cost per batch. Those costs explain throughput. Each event waits for the whole batch to finish.
- **The Async Blindspot:** In an asynchronous queue-based architecture, the **load generator (Locust)** only measures **ingestion latency** (time to append to Redpanda, tens to hundreds of ms with `0%` errors) — even when downstream workers are `OVERLOADED` with a 15-second E2E delay! You **must** combine load-generator metrics with downstream observability.

- **SLA in Lab 5:** p95 E2E latency ≤ `1000 ms` **and** lag ≤ `500` events (`SLA_P95_E2E_MS` and `SLA_MAX_LAG` in `config.py`). At least 95% of scored events should finish within one second of the producer timestamp. This measurement ends after scoring and enrichment. Log delivery and human response take additional time.

### 1.5 Three Complementary Bottleneck Signals

A single metric is never enough to prove a bottleneck. Always cross-check three signals together:
1. **Throughput mismatch:** Producer EPS exceeds Worker EPS.
2. **Backlog trajectory:** Redpanda `consumer_lag` grows and fails to drain.
3. **Utilization & latency composition:** Worker `utilization_pct` approaches 90–100% while `queue_wait_ms` dominates `e2e_latency_ms`.

### 1.6 High-Load ML Acceleration & Serving Patterns

| Pattern | Core Idea | Trade-off / System Law |
|---|---|---|
| **Micro-Batching** (`sklearn-batch`) | Poll `N` events at once (`batch_size=64`), encode into a single contiguous `float32` NumPy matrix, call model once per batch. | Amortizes Python/loop/framework overhead across `N` events; adds tiny per-batch collection delay. |
| **Compiled Runtime** (`treelite`) | Export the trained tree ensemble (`IsolationForest`) into a portable **Treelite (`.tl`)** representation and execute with the C++ **GTIL** engine. | **Amdahl's Law:** the total speedup is limited by the part you did not accelerate. Once inference is fast, other costs decide the throughput: here the external lookup (`--enrich-ms`), then preprocessing and I/O. |
| **Decoupled Dynamic Batching Server** (`lab5-server`, mini-Triton) | Move the model out of consumer processes into a dedicated HTTP inference service (`:8095`) that coalesces concurrent requests from multiple workers within `max_wait_ms` / `max_batch_size`. | Loads the model **once** in memory and batches across workers (critical for large ML/DL models), at the cost of a local HTTP hop + `max_wait_ms` accumulation window. |
| **Horizontal Scaling & Partitioning** (`secops.raw.4p` + `--workers 4`) | Split a topic into `P` partitions and run up to `P` parallel consumer-group workers. | Launching more workers than partitions leaves extra workers idle. On laptop CPUs, running `4 workers × auto threads` causes **CPU thread oversubscription** — cap per-worker threads (`--threads 1`). |
| **Backpressure & Graceful Degradation** | Regulate flow or shed low-priority work (e.g., trace sampling) before queues grow unboundedly and collapse the pipeline. | Prevents timeout cascades while preserving core detection visibility. |

---

## 2. Observability Terminology & How Lab 5 Implements It

**Observability** is the ability to understand a distributed system's internal state from its external outputs. Modern observability (via **OpenTelemetry / OTLP**) rests on **three correlated pillars**:

1. **Metrics** *(What is happening at aggregate scale?)* — Cheap numeric time-series emitted for **100% of traffic**:
   - **Counters** (monotonically increasing totals, e.g., `lab5.events.processed`),
   - **Gauges** (point-in-time readings, e.g., `lab5.consumer.lag`, `lab5.worker.utilization_pct`),
   - **Histograms** (value distributions in explicit buckets enabling **p50 / p95 / p99**, e.g., `lab5.e2e_latency.ms`).
2. **Distributed Traces** *(Where did a single request spend time across services?)* — A tree of **Spans** sharing a single 128-bit **`TraceId`**.
   - **Context Propagation (W3C `traceparent`):** The producer injects a `traceparent` token into each sampled message (`_meta.traceparent`) and the worker forwards it in HTTP headers to `lab5-server`. This stitches **Locust → Redpanda → Worker → Dynamic Batch Server** into one **Trace Waterfall**.
   - **Trace Sampling:** Emitting a trace for 100% of events at high EPS creates CPU and storage overhead. The lab records metrics for all events and emits an alert for every positive prediction. It samples traces separately (default 10% per POST and per worker batch without a parent). Compare counters with unique logged event IDs to verify delivery.
3. **Structured Logs** *(What exact security event occurred?)* — Rich JSON/attribute records emitted for detected anomalies, linked to a `TraceId` when the worker sampled the batch. Search `EventName:"lab5.run.start"` for the experiment settings and `EventName:"security.anomaly"` for detections.

### Component-by-Component Implementation & Where to Look

| Component in Lab 5 | Implementation Details | What & Where to Inspect |
|---|---|---|
| **Locust Producer** (`src/lab5/locustfile.py`) | Native `HttpUser` posting JSON batches to Redpanda Pandaproxy (`:8082`). Injects `_meta.produced_ts_ms`, `_meta.run_id`, `_meta.load_profile`, and sampled W3C `_meta.traceparent`. Emits OTel span `produce.security_event` and counter `lab5.events.produced`. | **Locust UI (`http://localhost:8089`):** live RPS, ingestion latency, failure rate (`0%` even when downstream is overloaded!).<br>**ClickStack (`:8080`) → Traces:** query `ServiceName:"lab5-locust-producer"`. |
| **Redpanda + Pandaproxy** (`compose.yml`, `src/lab5/consumer.py`) | Single-node Redpanda with two interfaces: the HTTP Pandaproxy (`:8082`) for the **producer** and the native Kafka protocol (`:9092`) for the **workers**. Pre-creates `secops.raw.1p` (1 partition) and `secops.raw.4p` (4 partitions). Every worker start creates a new consumer group at the end of the topic and ignores events with another `run_id`, so runs never mix. | **ClickStack Dashboard:** tile *Consumer Lag* (`lab5.consumer.lag`, summed over workers).<br>**Optional Redpanda Console (`:8081`):** raw messages and consumer groups (start with `--profile debug`). |
| **AI Worker(s)** (`src/lab5/worker.py`, `src/lab5/engines.py`, `src/lab5/telemetry.py`) | Polls batches from Redpanda, extracts W3C `traceparent`, runs chosen engine (`sklearn-single`, `sklearn-batch`, `treelite`, `remote`), maps anomalies to MITRE ATT&CK, commits offsets, and exports OTLP HTTP to `:4318` every 2s. | **ClickStack Dashboard (`:8080`):** Processed events (`lab5.events.processed`), Utilization (`lab5.worker.utilization_pct`), Latency p50/p95 (`lab5.queue_wait.ms`, `lab5.inference.ms`, `lab5.e2e_latency.ms`).<br>**ClickStack → Logs:** filter `EventName:"security.anomaly"` for `mitre.tactic`, `mitre.technique`, `ml.anomaly_score`, `host.name`, `user.name`.<br>**Locust terminal:** 2-second live health status (`[NORMAL]`, `[HIGH_LOAD]`, `[OVERLOADED]`). |
| **Dynamic Batching Server** (`src/lab5/server.py`) | Starlette + Uvicorn ASGI service (`:8095`) with an async `asyncio.Queue` batcher (`--max-batch-size`, `--max-wait-ms`) backed by `Treelite GTIL`. Extracts `traceparent` header and emits span `inference_server.dynamic_batch` + metrics `lab5.server.dynamic_batch_size`, `lab5.server.batch_wait_ms`, `lab5.server.inference_ms`. | **Health endpoint (`http://localhost:8095/health`)** or **Streamlit sidebar:** total batches & average dynamic batch size.<br>**ClickStack → Traces:** open any `exp5_dynbatch` trace to see the **3-service waterfall** (`locust → worker → inference-server`) and `lab5.requests_coalesced` attribute. |
| **ClickStack Local** (`compose.yml`, `dashboards/lab5_clickstack.json`) | Bundles OTel Collector (`:4318`, 1s batch flush), ClickHouse (`:8123`, user `api`/`api`), and HyperDX UI (`:8080`, no auth). Stores data in `otel_traces`, `otel_logs`, `otel_metrics_gauge`, `otel_metrics_histogram`, `otel_metrics_sum`. | **Dashboards (`:8080`):** import `dashboards/lab5_clickstack.json` for 4 summary cards and 9 analysis panels.<br>**Search (`:8080`):** switch between **Logs** (SIEM alerts) and **Traces** (Waterfalls). |
| **Streamlit Companion** (`app.py`, `src/lab5/export.py`) | Queries ClickHouse (`:8123`) directly, correctly aggregating cumulative OTel histograms/counters across workers and runs. | **Tab 1 (`:8501`):** offline CPU batching & Amdahl's Law benchmark.<br>**Tab 2 (`:8501`):** cross-`run_id` comparison table with SLA `PASS/FAIL`, Throughput vs p95 scatter, and **Download CSV**. |

---

### Reading the security impact

The synthetic generator supplies `label_hint` for evaluation. Workers compare this label with the decision after inference. A model false negative is a scored attack without an alert. An event waiting in Kafka has no decision yet. Report coverage and late alerts alongside precision and recall.

Each event contributes its own queue and end-to-end time to the histograms. The worker span records batch size, number of anomalies and maximum queue time. Spans measure processing while queue delay begins at the producer. A shared batch continues one parent trace, so trace counts cannot estimate attack prevalence.

## 3. How Load & Pipeline Behavior Are Controlled (and Where Effects Appear)

### 3.1 Controlling Incoming Load (Locust & Event Generation)

You can control load at three levels:

1. **Interactive Web UI (`http://localhost:8089`):**
   - **Number of users:** By default each simulated endpoint targets 5 HTTP requests/sec (`constant_throughput` uses **Requests Per User**). So `10 users` *request* up to 50 req/s and `40 users` up to 200 req/s. The **achieved** rate is lower on a slow machine (about 100 req/s with 40 users on an old 4-core laptop), because a user waits for each answer and Locust itself needs CPU. Use the measured RPS in your report.
   - **Ramp up (Spawn rate):** How fast users are added per second (controls burst steepness).
   - **Custom UI fields (built into `locustfile.py`):**
     - `--run-id`: isolates your experiment in ClickStack & ClickHouse.
     - `--requests-per-user` sets the target POST rate per user (5 by default). `--attack-percent` sets the compromised user weight (30%). The actual mix depends on how many users are active.
     - `--drain-seconds` allows up to 15 seconds by default for the queue to clear after traffic stops. The next experiment starts at the end of the topic.
     - `--target-topic`: `secops.raw.1p` or `secops.raw.4p`.
     - `--produce-batch`: events packed into one HTTP POST (`1` by default). To get more EPS, raise this value rather than the number of users: it costs much less CPU.
     - `--trace-sample-rate`: probability of starting a trace per HTTP POST (`0.0` to `1.0`).

2. **Built-in Automated Load Shapes (`--shape`):** choose **Shape** in the form. The schedule controls users and ramp up. Run time can cap the schedule.
   - `normal`: `5 users` for 60s
   - `burst`: `5 → 40 → 5 users` over 45s
   - `sustained`: `50 users` for 60s
   - `attack_surge`: `5 → 40 → 5 users` over 55s with a 30s peak; use it with `--produce-batch 5`
   - `step`: `10 → 25 → 50 → 80 users` in 15s steps (use sustained lag growth to bracket the **saturation point**)

3. **Code-Level Customization (Encouraged for Your Custom Experiment!):**
   - In **`src/lab5/locustfile.py`**:
     - Add your own custom schedule to `_SHAPE_SCHEDULES` (e.g., double-burst, sawtooth, or prolonged ramp).
   - In **`src/lab5/events.py`**:
     - Modify `generate_event()` to introduce new attack patterns, heavier command-line payloads, or different feature distributions and observe how detection rates and alert-logging volume respond.

### 3.2 Tuning the Analysis Pipeline (Worker & Model Server)

Use **Custom parameters** in Locust. Each option below also works on the Locust CLI. Locust forwards the values to the appropriate processes. The model server starts only for `remote`.

| Knob | Command / Flag | What It Changes |
|---|---|---|
| Inference engine | `--engine sklearn-single \| sklearn-batch \| treelite \| remote` | Switches between 1-by-1 Python, vectorized sklearn, compiled C++ Treelite, or decoupled Dynamic Batching server. |
| Consumer micro-batch | `--batch-size 1 \| 16 \| 64 \| 256` | Number of events scored per batch inside the worker. |
| Partition count | `--target-topic secops.raw.1p` vs `secops.raw.4p` | Maximum parallel consumers that can actively read in one consumer group. |
| Worker parallelism | `--workers 1 \| 2 \| 4` | Number of parallel consumer-group worker processes. |
| CPU thread budget | `--threads 0 \| 1 \| 2` | Limits Treelite OpenMP threads per worker to prevent CPU contention when running multiple workers. |
| Simulated lookup | `--enrich-ms 0 \| 2` | Blocking threat-intelligence lookup per event (I/O wait, no CPU). Limits one worker to `1000 / enrich_ms` EPS, so only more workers help. |
| Dynamic batching window | `--max-batch-size 64 --max-wait-ms 15` | Controls how aggressively `lab5-server` trades extra wait milliseconds for larger cross-worker batches. |
| Trace sampling | `--trace-sample-rate 1.0 \| 0.10 \| 0.0` | Controls observability CPU/storage overhead under high load. |

### 3.3 Cause-and-Effect Map: Where Each Change Shows Up

| What You Change | Expected Effect | Where You See It |
|---|---|---|
| Increase Locust `Users` or `--produce-batch` | Arrival rate $\lambda$ rises; once $\lambda > \mu$, lag & `queue_wait_ms` climb sharply while Locust stays `0%` errors | **Locust UI (`:8089`)** (RPS rises, 0% fails) vs **ClickStack Dashboard (`:8080`)** (`consumer.lag` & `e2e_latency` spike) |
| Increase **Attack Percent** | More anomalies detected → higher SIEM alert log volume | **ClickStack → Logs** (`EventName:"security.anomaly"`) & **MITRE table** in ClickStack / Streamlit |
| Switch `sklearn-single` → `sklearn-batch` → `treelite` | `mean_inference_ms` drops by one to two orders of magnitude; worker `utilization_pct` drops; lag drains; the share of preprocessing grows | **ClickStack Dashboard** (*Queue Wait vs Inference*, *Utilization*) & **Streamlit Tab 2** (*Where the time goes*) |
| Switch `treelite` → `remote` (`lab5-server`) | Model loaded once; concurrent worker calls coalesce into larger server batches; small HTTP + `batch_wait_ms` hop appears | **ClickStack → Traces** (3-service waterfall with `inference_server.dynamic_batch`) & **`http://localhost:8095/health`** |
| Switch `1p/1w` → `4p/4w` (+ `--threads 1`) | Total cluster throughput scales up; burst/surge lag drains faster; `--threads 1` stabilizes p95/p99 on multi-core laptops | **ClickStack Dashboard** (*Throughput*, *Consumer Lag*) & **Streamlit Tab 2** (*Throughput vs p95 scatter*) |
| Change `--trace-sample-rate 1.0` → `0.05` | Dramatically fewer trace spans stored in ClickHouse & lower worker CPU overhead, while 100% of metrics & alert logs remain intact | **ClickStack → Traces** (span count) & **ClickStack Dashboard** (`worker.cpu_pct`) |

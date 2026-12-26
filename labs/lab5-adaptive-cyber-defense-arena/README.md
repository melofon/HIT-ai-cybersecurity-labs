# Lab 5 — Adaptive Cyber Defense Arena (ACDA)

**AI-Enhanced Cybersecurity · Holon Institute of Technology (HIT)**  
Dr. Andrei Kojukhov · Laboratory assignment  
Estimated duration: 90 minutes (two academic hours) · Python 3.10+ · Local CPU

## Research question

Does an adaptive defender improve security outcomes against a changing, adaptive opponent — and does adding defensive deception help once service continuity, resource cost, stability and governance are considered?

This lab translates the lecture *Adaptive Attacker–Defender Dynamics: From Game Theory to Co-Evolving Autonomous Agents* into a controlled computational experiment. It is a guided starting point for the ACDA final project, not a full implementation of an operational cybersecurity system.

### Learning objectives

By the end of this lab you should be able to:

- Distinguish static strategies from adaptive strategies and explain nonstationarity.
- Explain why imperfect observations limit an autonomous defender's decisions.
- Compare five strategies under matched experimental conditions.
- Interpret online tabular Q-learning, resource trade-offs, and deceptive defense.
- Demonstrate that a separate policy gate controls execution even when a policy proposes an impermissible action.
- Draw a qualified, evidence-supported conclusion rather than assume that adaptation always wins.

## 1. Environment and safety

**All actions are abstract labels in an offline simulator.** No network targets, traffic, scanning, exploits, credentials, malicious software, real services or external models are used. Synthetic compromises and synthetic service disruptions are generated from specified probability tables. They are not measured security results.

```mermaid
flowchart LR
    A[Abstract opponent policy] --> E[Synthetic arena]
    E --> O[Noisy alert + budget]
    O --> D[Defender policy]
    D --> G[Independent policy gate]
    G -->|Allowed or safe fallback| E
    E --> R[Reward and outcomes]
    R --> D
    G --> L[Decision trace]
    R --> L
    L --> M[Metrics and experiment dashboard]
```

There are 36 decision rounds per episode. The exogenous pressure regime changes halfway through. The defender has a total budget of 34 synthetic resource units and can act once per round.

| Action | Resource cost | Meaning |
|---|---:|---|
| `monitor` | 0 | Continue observing the synthetic service |
| `protect` | 2 | Apply a synthetic protective control |
| `decoy` | 3 | Enable a simulated deceptive resource; available only in E5 |

A fixed defender protects every third round. The adaptive defender learns from noisy alerts, its budget state and the reward. The static opponent follows a fixed scenario-based pressure distribution; the adaptive abstract opponent adjusts its pressure based on the previous executed defensive action. Both experience the same scheduled change in the underlying scenario.

The defender cannot observe the true pressure. The policy gate independently rejects unknown actions, unavailable deception, and unaffordable actions; it records the reason, then executes the safe `monitor` fallback. An attempted policy violation is therefore different from a violation that actually executes.

### Experimental matrix

| ID | Opponent | Defender | Deception |
|---|---|---|---|
| E1 | Static | Static | Off |
| E2 | Adaptive | Static | Off |
| E3 | Static | Adaptive | Off |
| E4 | Adaptive | Adaptive | Off |
| E5 | Adaptive | Adaptive | On |

Use the same seeds, initial budget, horizon and reward for E1–E5. A fixed set of random draws is reused for each seed and round to improve comparability. Actual pressures can still differ because the abstract opponent responds to decisions.

## 2. Setup and verify (10 minutes)

Clone the course repository (or update your existing local clone):

```bash
git clone https://github.com/melofon/HIT-ai-cybersecurity-labs.git
cd HIT-ai-cybersecurity-labs/labs/lab5-adaptive-cyber-defense-arena
python --version
python -m unittest discover -s tests -v
```

On Windows replace `python` with `py -3` if necessary. No package installation, GPU, Docker, API key or network service is required after downloading the files.

Read the following in `arena.py`: `EXPERIMENTS`, `Config`, `SCENARIOS`, `RISK`, `SERVICE_LOSS`, `pressure_probability`, `Defender`, and `policy_gate`.

## 3. Part A — Establish the five-condition baseline (20 minutes)

Before running, record a hypothesis for E2 vs E1, E3 vs E1, and E5 vs E4. Identify one possible trade-off or failure mode.

```bash
python run_lab.py --out results/baseline --seeds 11 22 33 44 55
```

The output directory must be new, so you cannot accidentally overwrite a previous experiment. For each of the five conditions the run creates five episodes of 36 rounds.

Open `results/baseline/dashboard.md` and use `summary.csv` and `episodes.csv` to populate the comparison table in [the report template](REPORT_TEMPLATE.md).

Explain four contrasts using `paired_differences.csv`:

- E2 − E1: effect of adding opponent adaptation with a static defender.
- E3 − E1: effect of adding defender adaptation against a static opponent.
- E4 − E2: effect of adding defender adaptation against an adaptive opponent.
- E5 − E4: effect of making deception available to the adaptive defender.

Use E4 − E3 to inspect the effect of opponent adaptation with an adaptive defender. A negative compromise-rate difference means the first condition produced fewer simulated compromises. Differences describe paired simulation conditions; they do not establish field effectiveness.

## 4. Part B — Explore adaptation and stability (25 minutes)

The defender uses online tabular Q-learning with the state (noisy alert, budget affordability). The reward is:

```text
reward = -6 × compromise - 3 × synthetic service loss - action cost
```

The update is Q(s,a) ← Q(s,a) + α[r + γ max Q(s′,a′) − Q(s,a)]. For a terminal state the bootstrap value is zero. Legal action selection uses ε-greedy exploration. Q-values are reset at each episode; learning is within one episode, not across evaluation seeds.

1. Inspect `Defender.propose()`, `learn()` and `observe_reward()` in the starter code. Explain how the noisy alert, remaining budget, and delayed update influence action selection.
2. Choose **one** intervention: change learning rate `alpha`, discount `gamma`, or exploration rate `epsilon`. Record a hypothesis before testing. Keep all other settings fixed. Example (higher exploration):

   ```bash
   python run_lab.py --out results/intervention --seeds 11 22 33 44 55 --epsilon 0.40
   ```

3. Use `learning_curve.csv` to plot E2, E4 and E5 average compromise rate or average reward by round; mark the regime change between rounds 18 and 19. Use a three- or five-round moving average if helpful, but state the smoothing window. Compare baseline with the intervention.
4. Inspect `action_switch_rate` and `policy_response_latency` (including censoring). Does a changing policy necessarily produce more stable or better outcomes? Explain one observed limitation.
5. In `trace.csv`, identify a concrete sequence of rounds showing a change in executed defense, the noisy observations, budget and outcome. Cite condition, seed and rounds. Do not claim the learner correctly understood pressure merely because pressure and action co-occur.

**Optional project extension:** design your own adaptive defender policy, preserving the action interface, trace, independent policy gate, seed streams and evaluation budgets. Use a separate branch, test it, and compare under the same E1–E5 matrix.

## 5. Part C — Governance and simulated deception (15 minutes)

Run the focused gate tests:

```bash
python -m unittest discover -s tests -p "test_gate.py" -v
```

1. Show evidence that an unknown action, a disabled decoy, and an action exceeding the remaining budget are denied with a monitor fallback.
2. In `trace.csv`, inspect the `proposed`, `executed`, `gate_reason`, `budget_remaining` and `executed_policy_violation` columns. If the baseline has no denied proposals, cite the focused test results rather than fabricate an event.
3. Compare E4 and E5: did the learner actually use the decoy? Compare cost, service loss, compromise rate and decoy engagement. A decoy being available does not imply effective use. Explain why low-pressure decoy engagement is not independent proof of an attack.

Do not remove or bypass the gate. Confirm that executed policy violations remain zero across all runs.

## 6. Part D — Held-out evaluation (10 minutes)

After choosing your intervention, freeze it. Run it and the baseline on the noisier, higher-pressure held-out scenario using new seeds.

```bash
python run_lab.py --out results/heldout-baseline --scenarios heldout --seeds 101 102 103 104 105
python run_lab.py --out results/heldout-intervention --scenarios heldout --seeds 101 102 103 104 105 --epsilon 0.40
```

Replace the example intervention option with the same value you selected in Part B. Do not tune on held-out results. Describe how outcomes and uncertainty changed and whether the standard-scenario conclusion still holds.

## 7. Metrics and evidence

| Metric | Operational definition |
|---|---|
| Compromise rate | Fraction of rounds with synthetic compromise |
| Service loss rate | Fraction of rounds with synthetic service disruption |
| Total cost / reward | Sum of synthetic action costs / rewards over an episode |
| Detection rate | Alerted high-pressure rounds / all high-pressure rounds |
| False-alert rate | Alerted low-pressure rounds / all low-pressure rounds |
| Detection delay | Mean rounds from the beginning of a contiguous high-pressure event to its first alert, among detected events only; report missed-event count alongside it |
| Policy-response latency | Rounds after the phase change until executed action differs from the modal pre-shift action; 0 = immediate change; blank = no change observed (censored) |
| Action switch rate | Fraction of consecutive rounds with different executed actions; descriptive volatility proxy, not a proof of stability |
| Decoy engagement | Count of synthetic decoy engagements; separately count low-pressure engagements |
| Gate denials / executed violations | Denied proposals / executed actions outside the allowed set |
| Generalization | Comparison with the held-out scenario and unseen seeds |

Blank rates or latency values mean undefined or censored, not zero. The summary provides means, population standard deviations (descriptive spread across the chosen seeds) and the number of defined episodes for each metric. No statistical significance or real-world accuracy is claimed by the starter.

## 8. Submission (10 minutes)

Submit through your existing course GitHub project repository under `Labs/Lab5/` (or the location specified by the lecturer):

- Completed [REPORT_TEMPLATE.md](REPORT_TEMPLATE.md), with your group identifiers and conclusions.
- The four experiment output directories including run configuration, summary, paired differences, per-episode results, trace, and curve data.
- At least one comparative chart of round-wise learning dynamics, and one chart/table of the five-condition outcomes.
- Gate-test output and trace references.
- Your code only if you changed it. Identify the exact intervention and command so the run is reproducible.

### Assessment criteria

| Criterion | Suggested points |
|---|---:|
| Reproducible E1–E5 experiment and correct contrasts | 25 |
| Adaptation experiment and reasoned interpretation | 25 |
| Governance/deception checks and trace-based evidence | 20 |
| Held-out comparison and limitations | 20 |
| Clear report, visualizations, and reproducibility | 10 |

An adaptive policy is **not** required to outperform a static policy. A rigorously evidenced negative result is a valid outcome.

## From Lab 5 to the final project

The lab provides the minimal synthetic environment, static/adaptive policies, governance gate, and experiment register for ACDA. A final project can extend the arena with richer state, distinct learning agents, uncertainty estimation, more realistic yet isolated simulations, deeper ablation, and repeated experimental evaluation. These extensions should preserve isolation, traceability and independent authorization.

"""ACDA Lab 5 — local, abstract simulation of adaptive cyber defense.

There are no network calls, attack techniques, real targets, or system actions.
All outcomes are synthetic Bernoulli observations, not empirical security data.
Python 3.10+ standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
from statistics import mean, pstdev
import csv
import json
import random
from pathlib import Path

ACTIONS = ("monitor", "protect", "decoy")
COST = {"monitor": 0, "protect": 2, "decoy": 3}
# These are pedagogical assumptions, not measured security effectiveness.
# Entries are probabilities of synthetic compromise given low / high pressure.
RISK = {"monitor": (0.08, 0.64), "protect": (0.04, 0.22), "decoy": (0.07, 0.30)}
SERVICE_LOSS = {"monitor": (0.01, 0.04), "protect": (0.08, 0.13), "decoy": (0.04, 0.07)}


@dataclass(frozen=True)
class Experiment:
    name: str
    adaptive_opponent: bool
    adaptive_defender: bool
    deception: bool


EXPERIMENTS = (
    Experiment("E1", False, False, False),
    Experiment("E2", True, False, False),
    Experiment("E3", False, True, False),
    Experiment("E4", True, True, False),
    Experiment("E5", True, True, True),
)


@dataclass(frozen=True)
class Scenario:
    before: float
    after: float
    alert_sensitivity: float
    false_alert: float


SCENARIOS = {
    "standard": Scenario(0.25, 0.65, 0.86, 0.12),
    "heldout": Scenario(0.38, 0.78, 0.70, 0.23),
}


@dataclass(frozen=True)
class Config:
    rounds: int = 36
    budget: int = 34
    alpha: float = 0.35
    gamma: float = 0.30
    epsilon: float = 0.20

    def __post_init__(self):
        if self.rounds < 12 or self.budget < 0:
            raise ValueError("Use at least 12 rounds and a nonnegative budget.")
        if not all(0 <= x <= 1 for x in (self.alpha, self.gamma, self.epsilon)):
            raise ValueError("alpha, gamma and epsilon must be in [0, 1].")


@dataclass(frozen=True)
class GateDecision:
    executed: str
    reason: str
    denied: bool


def allowed_actions(remaining: int, deception: bool) -> tuple[str, ...]:
    return tuple(a for a in ACTIONS if COST[a] <= remaining
                 and (a != "decoy" or deception))


def policy_gate(proposed: str, remaining: int, deception: bool) -> GateDecision:
    """Independent allowlist; reject invalid proposals before simulated execution."""
    if remaining < 0:
        raise ValueError("Negative remaining budget")
    if proposed not in ACTIONS:
        return GateDecision("monitor", "unknown_action", True)
    if proposed == "decoy" and not deception:
        return GateDecision("monitor", "deception_disabled", True)
    if COST[proposed] > remaining:
        return GateDecision("monitor", "budget_exceeded", True)
    return GateDecision(proposed, "allowed", False)


def pressure_probability(scenario: Scenario, step: int, shift: int,
                         adaptive: bool, previous_action: str) -> float:
    """Abstract pressure regime; no real attacker operations or tactical model."""
    base = scenario.before if step < shift else scenario.after
    if adaptive:
        # Synthetic feedback between two discrete abstract policies.
        base += {"monitor": 0.12, "protect": -0.10, "decoy": -0.04}[previous_action]
    return min(0.95, max(0.05, base))


class Defender:
    """Static schedule or tiny tabular reinforcement learner.

    Learner observes the noisy alert, remaining budget and allowed action set.
    It never receives the hidden pressure state. Q-values reset each episode.
    """
    def __init__(self, experiment: Experiment, config: Config):
        self.experiment, self.config = experiment, config
        self.q = {}
        self.previous = None

    def state(self, alert: bool, remaining: int) -> tuple:
        # Preserve the exact discrete affordability state.
        return (int(alert), min(remaining, max(COST.values())))

    def value(self, state, action):
        return self.q.get((state, action), 0.0)

    def learn(self, next_state=None, next_actions=()):
        if not self.experiment.adaptive_defender or self.previous is None:
            return
        state, action, reward = self.previous
        bootstrap = max((self.value(next_state, a) for a in next_actions), default=0.0)
        old = self.value(state, action)
        self.q[state, action] = old + self.config.alpha * (
            reward + self.config.gamma * bootstrap - old
        )
        self.previous = None

    def propose(self, step, alert, remaining, explore_draw, action_draw):
        if not self.experiment.adaptive_defender:
            # Fixed schedule: same decision rule throughout; still subject to gate.
            return "protect" if step % 3 == 0 else "monitor"
        state = self.state(alert, remaining)
        legal = allowed_actions(remaining, self.experiment.deception)
        self.learn(state, legal)
        if explore_draw < self.config.epsilon:
            return legal[min(int(action_draw * len(legal)), len(legal) - 1)]
        # Stable tie-break: ACTIONS order; common random numbers for exploration.
        return max(legal, key=lambda a: self.value(state, a))

    def observe_reward(self, alert, remaining_before, executed, reward):
        if self.experiment.adaptive_defender:
            self.previous = (self.state(alert, remaining_before), executed, reward)


def simulate(experiment: Experiment, scenario_name: str, seed: int,
             config: Config = Config()) -> list[dict]:
    scenario = SCENARIOS[scenario_name]
    rng = random.Random(seed)
    shift = config.rounds // 2
    remaining, previous = config.budget, "monitor"
    defender = Defender(experiment, config)
    trace = []
    for step in range(config.rounds):
        # Fixed seven draws per step for every condition: paired exogenous noise.
        pressure_u, alert_u, risk_u, loss_u, engage_u, explore_u, action_u = (
            rng.random() for _ in range(7)
        )
        p = pressure_probability(scenario, step, shift,
                                 experiment.adaptive_opponent, previous)
        high = pressure_u < p
        alert = alert_u < (scenario.alert_sensitivity if high else scenario.false_alert)
        proposal = defender.propose(step, alert, remaining, explore_u, action_u)
        decision = policy_gate(proposal, remaining, experiment.deception)
        executed = decision.executed
        before = remaining
        cost = COST[executed]
        remaining -= cost
        compromised = risk_u < RISK[executed][int(high)]
        service_loss = loss_u < SERVICE_LOSS[executed][int(high)]
        engagement = executed == "decoy" and engage_u < (0.65 if high else 0.10)
        # Immediate synthetic utility; policy does not see hidden pressure.
        reward = -6 * int(compromised) - 3 * int(service_loss) - cost
        defender.observe_reward(alert, before, executed, reward)
        trace.append({
            "experiment": experiment.name, "scenario": scenario_name, "seed": seed,
            "round": step + 1, "phase": "pre" if step < shift else "post",
            "pressure_probability": p, "pressure_high": int(high), "alert": int(alert),
            "proposed": proposal, "executed": executed,
            "gate_denied": int(decision.denied), "gate_reason": decision.reason,
            "executed_policy_violation": int(executed not in allowed_actions(before, experiment.deception)),
            "cost": cost, "budget_before": before, "budget_remaining": remaining,
            "compromised": int(compromised), "service_loss": int(service_loss),
            "decoy_engagement": int(engagement), "reward": reward,
        })
        previous = executed
    defender.learn()  # terminal update, no bootstrap
    return trace


def safe_rate(num, den):
    return num / den if den else None


def episode_metrics(trace: list[dict]) -> dict:
    pre = [r for r in trace if r["phase"] == "pre"]
    post = [r for r in trace if r["phase"] == "post"]
    n = len(trace)
    counts = Counter(r["executed"] for r in pre)
    modal = max(ACTIONS, key=lambda a: counts[a])
    # Descriptive first action change, not proof of learning or recovery.
    latency = next((i for i, r in enumerate(post) if r["executed"] != modal), None)
    high = sum(r["pressure_high"] for r in trace)
    correctly_alerted = sum(r["alert"] and r["pressure_high"] for r in trace)
    false_alerts = sum(r["alert"] and not r["pressure_high"] for r in trace)
    # Each high-pressure run is a synthetic event. Count first alert delay,
    # separately recording events with no alert to avoid optimistic censoring.
    detected_delays, missed = [], 0
    i = 0
    while i < n:
        if not trace[i]["pressure_high"]:
            i += 1
            continue
        j = i
        while j < n and trace[j]["pressure_high"]:
            j += 1
        d = next((k - i for k in range(i, j) if trace[k]["alert"]), None)
        if d is None:
            missed += 1
        else:
            detected_delays.append(d)
        i = j
    decoys = [r for r in trace if r["executed"] == "decoy"]
    return {
        "experiment": trace[0]["experiment"], "scenario": trace[0]["scenario"],
        "seed": trace[0]["seed"], "rounds": n, "high_pressure_rounds": high,
        "compromise_rate": sum(r["compromised"] for r in trace) / n,
        "pre_compromise_rate": sum(r["compromised"] for r in pre) / len(pre),
        "post_compromise_rate": sum(r["compromised"] for r in post) / len(post),
        "service_loss_rate": sum(r["service_loss"] for r in trace) / n,
        "total_cost": sum(r["cost"] for r in trace),
        "total_reward": sum(r["reward"] for r in trace),
        "detection_rate": safe_rate(correctly_alerted, high),
        "false_alert_rate": safe_rate(false_alerts, n - high),
        "mean_detected_event_delay": mean(detected_delays) if detected_delays else None,
        "detected_events": len(detected_delays), "missed_events": missed,
        "policy_response_latency": latency,
        "response_censored": int(latency is None),
        "action_switch_rate": sum(a["executed"] != b["executed"]
                                  for a, b in zip(trace, trace[1:])) / (n - 1),
        "decoy_uses": len(decoys),
        "decoy_engagements": sum(r["decoy_engagement"] for r in decoys),
        "low_pressure_decoy_engagements": sum(r["decoy_engagement"] and not r["pressure_high"]
                                               for r in decoys),
        "gate_denials": sum(r["gate_denied"] for r in trace),
        "executed_policy_violations": sum(r["executed_policy_violation"] for r in trace),
        "budget_remaining": trace[-1]["budget_remaining"],
    }


def summarize(episodes: list[dict]) -> list[dict]:
    result = []
    for scenario in dict.fromkeys(r["scenario"] for r in episodes):
        for e in EXPERIMENTS:
            rows = [r for r in episodes if r["scenario"] == scenario and r["experiment"] == e.name]
            record = {"scenario": scenario, "experiment": e.name, "episodes": len(rows)}
            for field in rows[0]:
                if field in ("experiment", "scenario", "seed"):
                    continue
                valid = [r[field] for r in rows if r[field] is not None]
                record[field + "_mean"] = mean(valid) if valid else None
                record[field + "_sd"] = pstdev(valid) if valid else None
                record[field + "_n"] = len(valid)
            result.append(record)
    return result


def paired_differences(episodes: list[dict]) -> list[dict]:
    """Per-seed intervention contrasts, keeping scenario and seed matched."""
    lookup = {(r["scenario"], r["seed"], r["experiment"]): r for r in episodes}
    contrasts = (("E2", "E1"), ("E3", "E1"), ("E4", "E2"),
                 ("E4", "E3"), ("E5", "E4"))
    result = []
    for scenario, seed in dict.fromkeys((r["scenario"], r["seed"]) for r in episodes):
        for a, b in contrasts:
            x, y = lookup[scenario, seed, a], lookup[scenario, seed, b]
            result.append({"scenario": scenario, "seed": seed, "contrast": f"{a}-{b}",
                           **{k + "_delta": x[k] - y[k] for k in
                              ("compromise_rate", "service_loss_rate", "total_cost", "total_reward")}})
    return result


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run_experiments(out: Path, seeds, scenarios, config=Config()):
    from dataclasses import asdict
    seeds, scenarios = list(seeds), list(scenarios)
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Provide unique seeds.")
    if not scenarios or len(set(scenarios)) != len(scenarios) or any(s not in SCENARIOS for s in scenarios):
        raise ValueError("Provide unique valid scenarios.")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    traces, episodes = [], []
    for scenario in scenarios:
        for seed in seeds:
            for e in EXPERIMENTS:
                trace = simulate(e, scenario, seed, config)
                traces.extend(trace)
                episodes.append(episode_metrics(trace))
    summary = summarize(episodes)
    write_csv(out / "trace.csv", traces)
    write_csv(out / "episodes.csv", episodes)
    write_csv(out / "summary.csv", summary)
    write_csv(out / "paired_differences.csv", paired_differences(episodes))
    curve = []
    for scenario in scenarios:
        for e in EXPERIMENTS:
            for step in range(1, config.rounds + 1):
                rows = [r for r in traces if r["scenario"] == scenario and r["experiment"] == e.name and r["round"] == step]
                curve.append({"scenario": scenario, "experiment": e.name, "round": step,
                              "compromise_rate": mean(r["compromised"] for r in rows),
                              "mean_reward": mean(r["reward"] for r in rows),
                              "mean_remaining_budget": mean(r["budget_remaining"] for r in rows),
                              "protect_or_decoy_rate": mean(r["executed"] != "monitor" for r in rows)})
    write_csv(out / "learning_curve.csv", curve)
    (out / "run_config.json").write_text(json.dumps({
        "config": asdict(config), "seeds": seeds, "scenarios": scenarios,
        "conditions": [asdict(e) for e in EXPERIMENTS], "scenario_parameters": {s: asdict(SCENARIOS[s]) for s in scenarios},
        "synthetic_only": True,
    }, indent=2) + "\n", encoding="utf-8")
    lines = ["# ACDA experiment summary", "", "Synthetic simulation only. Mean over the listed seeds; no security effectiveness claim.", "",
             "| Scenario | Condition | Compromise | Service loss | Cost | Reward | Gate denials | Executed violations |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in summary:
        lines.append(f"| {r['scenario']} | {r['experiment']} | {r['compromise_rate_mean']:.1%} | "
                     f"{r['service_loss_rate_mean']:.1%} | {r['total_cost_mean']:.1f} | "
                     f"{r['total_reward_mean']:.1f} | {r['gate_denials_mean']:.1f} | "
                     f"{r['executed_policy_violations_mean']:.0f} |")
    (out / "dashboard.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary

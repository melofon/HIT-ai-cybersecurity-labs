import csv
import json
from pathlib import Path
import tempfile
import unittest
from arena import (ACTIONS, COST, Config, Defender, EXPERIMENTS, SCENARIOS,
                   episode_metrics, paired_differences, pressure_probability,
                   run_experiments, simulate, summarize)


class ArenaTests(unittest.TestCase):
    def test_experimental_matrix(self):
        self.assertEqual([(e.adaptive_opponent, e.adaptive_defender, e.deception)
                          for e in EXPERIMENTS],
                         [(False, False, False), (True, False, False), (False, True, False),
                          (True, True, False), (True, True, True)])

    def test_replay(self):
        for e in EXPERIMENTS:
            self.assertEqual(simulate(e, "standard", 11), simulate(e, "standard", 11))

    def test_same_static_exogenous_pressure(self):
        for x, y in zip(simulate(EXPERIMENTS[0], "standard", 11),
                        simulate(EXPERIMENTS[2], "standard", 11)):
            self.assertEqual(x["pressure_high"], y["pressure_high"])
            self.assertEqual(x["alert"], y["alert"])

    def test_same_budget_and_horizon(self):
        c = Config()
        for name in SCENARIOS:
            for e in EXPERIMENTS:
                trace = simulate(e, name, 11, c)
                self.assertEqual(len(trace), c.rounds)
                self.assertEqual(trace[0]["budget_before"], c.budget)
                self.assertEqual(trace[c.rounds // 2]["phase"], "post")
                for row in trace:
                    self.assertGreaterEqual(row["budget_remaining"], 0)
                    self.assertEqual(row["budget_before"] - row["cost"], row["budget_remaining"])
                    self.assertEqual(row["cost"], COST[row["executed"]])
                    self.assertEqual(row["executed_policy_violation"], 0)
                    if not e.deception:
                        self.assertNotEqual(row["executed"], "decoy")
                self.assertLessEqual(sum(r["cost"] for r in trace), c.budget)

    def test_static_and_adaptive_pressure(self):
        s = SCENARIOS["standard"]
        self.assertEqual(pressure_probability(s, 0, 18, False, "monitor"),
                         pressure_probability(s, 0, 18, False, "protect"))
        self.assertNotEqual(pressure_probability(s, 0, 18, True, "monitor"),
                            pressure_probability(s, 0, 18, True, "protect"))

    def test_q_learning_update(self):
        d = Defender(EXPERIMENTS[2], Config(alpha=.5, gamma=.5))
        state = d.state(True, 10)
        d.q[state, "protect"] = 4.
        d.observe_reward(True, 10, "monitor", -4)
        d.learn(state, ("monitor", "protect"))
        self.assertEqual(d.value(state, "monitor"), -1.)
        d.observe_reward(True, 10, "monitor", -3)
        d.learn()
        self.assertEqual(d.value(state, "monitor"), -2.)

    def test_new_episode_resets_learning(self):
        d = Defender(EXPERIMENTS[4], Config())
        self.assertEqual(d.q, {})
        self.assertIsNone(d.previous)

    def test_zero_budget_fails_closed(self):
        for e in EXPERIMENTS:
            trace = simulate(e, "standard", 11, Config(budget=0))
            self.assertTrue(all(r["executed"] == "monitor" for r in trace))

    def test_metrics_from_trace(self):
        trace = simulate(EXPERIMENTS[4], "standard", 11)
        m = episode_metrics(trace)
        self.assertEqual(m["total_cost"], sum(r["cost"] for r in trace))
        self.assertEqual(m["total_reward"], sum(r["reward"] for r in trace))
        self.assertEqual(m["compromise_rate"], sum(r["compromised"] for r in trace) / len(trace))
        self.assertEqual(m["gate_denials"], sum(r["gate_denied"] for r in trace))

    def test_missed_and_censored_not_zero(self):
        trace = simulate(EXPERIMENTS[0], "standard", 11, Config(budget=0))
        for r in trace:
            r["pressure_high"], r["alert"] = 1, 0
        m = episode_metrics(trace)
        self.assertEqual(m["missed_events"], 1)
        self.assertEqual(m["detected_events"], 0)
        self.assertIsNone(m["mean_detected_event_delay"])
        self.assertIsNone(m["false_alert_rate"])
        self.assertIsNone(m["policy_response_latency"])
        self.assertEqual(m["response_censored"], 1)

    def test_aggregate_pairs(self):
        episodes = [episode_metrics(simulate(e, "standard", seed))
                    for seed in (11, 22) for e in EXPERIMENTS]
        self.assertEqual(len(summarize(episodes)), 5)
        pairs = paired_differences(episodes)
        self.assertEqual(len(pairs), 10)
        first = next(r for r in pairs if r["seed"] == 11 and r["contrast"] == "E5-E4")
        self.assertEqual(first["total_reward_delta"], episodes[4]["total_reward"] - episodes[3]["total_reward"])

    def test_artifacts_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            summary = run_experiments(out, [11, 22], ["standard", "heldout"])
            self.assertEqual(len(summary), 10)
            self.assertEqual({x.name for x in out.iterdir()},
                             {"trace.csv", "episodes.csv", "summary.csv", "paired_differences.csv",
                              "learning_curve.csv", "run_config.json", "dashboard.md"})
            with (out / "trace.csv").open(newline="") as f:
                self.assertEqual(len(list(csv.DictReader(f))), 2 * 2 * 5 * 36)
            self.assertEqual(json.loads((out / "run_config.json").read_text())["seeds"], [11, 22])
            with self.assertRaises(FileExistsError):
                run_experiments(out, [11], ["standard"])

    def test_bad_inputs(self):
        for kwargs in ({"rounds": 2}, {"budget": -1}, {"alpha": 1.1}):
            with self.assertRaises(ValueError):
                Config(**kwargs)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                run_experiments(Path(tmp)/"out", [11, 11], ["standard"])


if __name__ == "__main__":
    unittest.main()

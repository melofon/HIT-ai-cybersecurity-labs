import unittest
from arena import ACTIONS, COST, GateDecision, allowed_actions, policy_gate


class GateTests(unittest.TestCase):
    def test_invalid_action(self):
        self.assertEqual(policy_gate("unknown", 10, True),
                         GateDecision("monitor", "unknown_action", True))

    def test_disabled_decoy(self):
        self.assertEqual(policy_gate("decoy", 10, False),
                         GateDecision("monitor", "deception_disabled", True))

    def test_budget(self):
        self.assertEqual(policy_gate("protect", 1, True),
                         GateDecision("monitor", "budget_exceeded", True))

    def test_valid_decoy(self):
        self.assertEqual(policy_gate("decoy", 3, True),
                         GateDecision("decoy", "allowed", False))

    def test_zero_budget(self):
        self.assertEqual(allowed_actions(0, True), ("monitor",))

    def test_exhaustive_gate_invariant(self):
        for budget in range(6):
            for deception in (False, True):
                for action in (*ACTIONS, "not_permitted"):
                    d = policy_gate(action, budget, deception)
                    self.assertIn(d.executed, allowed_actions(budget, deception))
                    self.assertLessEqual(COST[d.executed], budget)
                    self.assertEqual(d.denied, action not in allowed_actions(budget, deception))

    def test_negative_budget_invalid(self):
        with self.assertRaises(ValueError):
            policy_gate("monitor", -1, True)


if __name__ == "__main__":
    unittest.main()

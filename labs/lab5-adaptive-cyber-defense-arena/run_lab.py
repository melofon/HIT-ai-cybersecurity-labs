"""Run the five ACDA Lab 5 conditions locally."""
import argparse
from pathlib import Path
from arena import Config, SCENARIOS, run_experiments


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path, help="New results directory (not overwritten)")
    p.add_argument("--seeds", type=int, nargs="+", default=[11, 22, 33, 44, 55])
    p.add_argument("--scenarios", choices=SCENARIOS, nargs="+", default=["standard"])
    p.add_argument("--rounds", type=int, default=36)
    p.add_argument("--budget", type=int, default=34)
    p.add_argument("--alpha", type=float, default=0.35)
    p.add_argument("--gamma", type=float, default=0.30)
    p.add_argument("--epsilon", type=float, default=0.20)
    a = p.parse_args()
    config = Config(a.rounds, a.budget, a.alpha, a.gamma, a.epsilon)
    run_experiments(a.out, a.seeds, a.scenarios, config)
    print((a.out / "dashboard.md").read_text(encoding="utf-8"))
    print(f"Evidence: {a.out.resolve()}")


if __name__ == "__main__":
    main()

# Lab 5 — ACDA experiment report

**Group:**  
**Students:**  
**Date:**  
**Repository / commit:**  

## 1. Research hypothesis

State your predictions for E2−E1, E3−E1 and E5−E4, and one likely trade-off. Record these before executing the baseline.

## 2. Experimental configuration and results

Python version:  
Baseline command:  
Intervention command and motivation:  
Seeds, rounds, budget and reward kept constant:  

Fill in the means across the five standard-scenario seeds from the baseline run.

| Condition | Compromise rate | Service loss rate | Total cost | Total reward | Detection rate | False-alert rate | Gate denials | Executed violations |
|---|---|---|---|---|---|---|---|---|
| E1 | | | | | | | | |
| E2 | | | | | | | | |
| E3 | | | | | | | | |
| E4 | | | | | | | | |
| E5 | | | | | | | | |

Discuss the paired differences E2−E1, E3−E1, E4−E2, E4−E3 and E5−E4. Report direction, variation across seeds, and cost/service trade-offs.

## 3. Adaptation and stability

- Explain the state, action, reward and Q-learning update in your own words.
- Which hyperparameter did you change, why, and what changed in E3–E5?
- Attach the round-wise comparative chart; identify the phase shift.
- Cite a trace by seed, condition and round numbers. Explain what the agent could observe.
- Compare switch rate and policy-response latency (including censored episodes); distinguish these proxies from actual learning quality.

## 4. Governance and deception

- Include gate-test output for all three denial reasons.
- Identify a trace row with denial if present; otherwise explicitly state none was observed in the run.
- Confirm budget and executed violations.
- Compare E4 and E5, including actual decoy use, engagement and resource/service trade-offs.

## 5. Held-out evaluation

Commands and fixed intervention:  
Compare the baseline and intervention under both scenarios; include uncertainty across seeds and describe generalization limitations.

## 6. Conclusion and Meta-AI reflection

What evidence supports or contradicts your hypothesis? What assumption in the simulator most affects the conclusion? Which action would you authorize in a real setting **only after** further validation, and what information and approvals would you require? Distinguish synthetic outcomes, observations, inference and human decision responsibility.

## 7. Reproducibility checklist

- [ ] Four result directories and exact commands
- [ ] All five conditions, five matched seeds per scenario/run
- [ ] At least two comparative visualizations
- [ ] Gate test output and trace references
- [ ] No real network activity, no external models
- [ ] Limitations and negative results reported honestly

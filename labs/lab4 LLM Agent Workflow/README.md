# Lab 4 · LLM Agent Workflow

## Run the lab

From the repository root:

```powershell
cd "labs/lab4 LLM Agent Workflow"
uv sync --locked --python 3.12
uv run --locked streamlit run app.py --server.address localhost
```

Open <http://localhost:8501>. Select an example or type a complete question. The
chat retains the trace for each turn. Each request is classified independently.
Stop Streamlit with Ctrl+C.

- **Demo** is the default. It uses scripted model replies and the real Python
  tools without keys, API calls, or token usage. Use the example picker to
  exercise the supported scenarios.
- **Groq** uses two live models listed on the
  [Groq Free Plan](https://console.groq.com/docs/rate-limits).
  Copy `.env` to `.env.local`, then fill in `GROQ_DEFENDER_API_KEY` and
  `GROQ_TICKETS_API_KEY`. The same Free Plan key can be used in both fields.
  The two model IDs are configured separately. Select **Groq** in the UI or set
  `LAB_MODE=groq` in `.env.local` before starting Streamlit. Keep the tracked
  `.env` as a template with placeholder values.

## Student assignment

Design, implement, and document a defensive agent workflow for a scenario with
a clear policy boundary. Start with the ticket workflow or adapt it to another
scenario. Use [AGENT.md](AGENT.md) as your functional design example.

1. Run the sample prompts in **Demo**. Follow the defender's decision, the
   tool arguments and result, and the final answer. Compare a route with seats,
   a sold-out route, an unknown route, a destination question, an ambiguous
   request, and an out-of-scope request.
2. Define a policy agent and a protected answering agent. Edit the instructions
   and output schema in `agents.py`, the threshold and routing in `workflow.py`,
   and the tool functions or data in `tickets.py`. Keep the decision point
   before the protected agent. Give each component a clear responsibility.
3. Change the routing threshold and rerun the ambiguous example. Explain why
   the same score can lead to a different route. Adjust the policy and, if
   using Groq, compare live decisions on in-scope, mixed, and out-of-scope
   requests. Use harmless test requests and record any false allow or false
   block you observe. To adapt the fixed scenarios, edit `lab_support/demo.py`.
4. Update `AGENT.md` with the purpose, allowed scope, component responsibilities,
   tool contracts, routing logic, and security rationale. Include sample traces
   for both allow and block. Show how you verified that blocked requests never
   reach the protected agent or its tools. Update the Streamlit diagram if your
   workflow changes.

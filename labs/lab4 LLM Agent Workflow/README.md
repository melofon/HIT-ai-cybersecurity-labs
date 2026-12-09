# Lab 4 · LLM Agent Workflow

## Run the lab

From the repository root:

```powershell
cd "labs/lab4 LLM Agent Workflow"
uv sync
uv run streamlit run app.py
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

---

## Student assignment

### Goal

The goal of this lab is to understand how to **design an LLM agent** and how to
define its **scope (boundaries and constraints)**. In the provided example
(`agents.py`, `workflow.py`, `tickets.py`, `app.py`), the business scope is
defined once in `AGENT_SCOPE` and shared between:

- the **main agent**, which uses it to stay focused on its role, and
- the **defender agent**, which checks requests against the same scope to
  protect the service from misuse.

Using the provided project and [AGENT.md](AGENT.md) as a reference example, you
must **specify, implement, and briefly document your own two-agent system**.
Your agent does not need to be complex, **but the design must be original**
(not a minor edit of the train-ticket example).

### System design requirements

1. **System (or main agent) name**
   - Give your system or main agent a clear, descriptive name.

2. **Main agent — purpose, scope, tool(s), and internal knowledge**
   - Design an agent that performs a concrete **business or technical function**.
   - **Technical requirements:**
     - Define a clear **purpose and scope** that is passed into the agent's
       system prompt (`instructions`).
     - Provide **at least one tool** (a Python function). You do **not** need
       real hardware or paid services — simulating device state or data in
       Python code (or calling a free public API, such as a weather API) is
       completely fine.
     - Design the agent to also use the LLM's **internal knowledge**, so it can
       answer open-ended questions within its scope (not only call a tool).

3. **Second agent — Defender (or another second agent role)**
   - Add a second agent that protects the service from misuse. Examples of
     defender designs include:
     - **Input gate / classifier** (as in the provided example): evaluates the
       user's question against the scope and rejects out-of-scope or misuse
       requests.
     - **Input rewriter / sanitizer**: rephrases the user's question when
       needed to keep it safe and within scope before passing it to the main
       agent.
     - **Output reviewer / rewriter**: checks or rephrases the main agent's
       response to ensure it was not provoked into an off-policy or incorrect
       answer.
   - **Alternative designs:** Any other working system consisting of **at least
     two agents** and **at least one tool** is also acceptable as a valid
     solution for this lab.

### Ideas for your agent

You may pick and adapt one of these ideas or invent your own:

1. **Institute / University Information Assistant** — Looks up simulated campus
   departments, office hours, or room availability via tools and answers
   open-ended questions about study tracks, campus life, and academic guidance.
2. **Smart Room Controller (Lights & AC)** — Controls simulated room devices
   (lights, air conditioner temperature/mode, blinds) stored in Python variables
   via tools, and answers general questions about indoor comfort or energy
   saving.
3. **Car Driving & Navigation Assistant in Israel** — Tracks simulated car and
   trip state across Israel (current city, destination, fuel/battery level,
   eco/sport mode) via tools, and answers questions about Israeli roads,
   driving rules, or places along the route.
4. **Weather & Outdoor Activity Advisor (Public API)** — Calls a free public
   weather API (for example, [Open-Meteo](https://open-meteo.com/), which
   requires no API key) via a tool, and gives open-ended recommendations on
   clothing, travel, or outdoor activities.
5. **Library / Bookstore Assistant** — Checks simulated book availability and
   borrowing status via tools, and recommends books or discusses authors,
   genres, and literary background from internal knowledge.
6. **Clinic / Pharmacy Info Desk** — Checks simulated clinic hours, doctor
   schedules, or over-the-counter stock via tools, and answers general visitor
   questions while a defender blocks requests for medical diagnosis or
   prescriptions.
7. **IT Helpdesk & Service Status Assistant** — Queries simulated service
   uptime or support ticket status via tools, and explains general IT
   troubleshooting concepts (VPN, DNS, password hygiene) within company policy.
8. **Restaurant & Menu Assistant** — Checks simulated table availability,
   dishes, and allergen lists via tools, and answers general culinary or
   dietary questions about the menu.
9. **Fitness & Gym Assistant** — Tracks simulated workout logs or class
   availability via tools, and answers open-ended questions about exercise
   technique, warm-ups, and training plans.
10. **Personal Expense & Currency Helper** — Logs/reads simulated expenses (or
    fetches exchange rates from a free public API) via tools, and answers
    general personal-budgeting questions.

### What will be evaluated

Submit your updated code and documentation (for example, an updated
`AGENT.md` or a short report). Grading is based on:

1. **System description:**
   - Overall system name and purpose/scope.
   - Description of **each agent**: its role, constraints/requirements, and how
     the agents interact.
   - Description of the **tool(s)** (parameters, return values, simulated state
     or external API).
2. **Implementation:**
   - A working system with at least two agents and at least one tool, where the
     defined scope is reflected in the prompts and workflow.
3. **Example usage and results:**
   - **Screenshots** of the running application **or transcripts of real
     dialogues** showing both normal in-scope operation (tool call + internal
     knowledge) and the second agent / boundary in action (e.g. a blocked,
     rephrased, or corrected request).

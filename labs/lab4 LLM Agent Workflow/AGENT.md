# Agent design example · Train Ticket Information Assistant

## 1. System name and purpose

**System name:** Train Ticket Information Assistant (`Paris` departure desk)

**Purpose:** Help travelers check fictional train routes and seat availability
from Paris and answer open-ended travel questions about the served destinations
so a tourist can decide whether to buy a ticket.

### Shared scope (`AGENT_SCOPE`)

In [agents.py](agents.py), the assistant's boundaries are defined once in the
`AGENT_SCOPE` constant and passed into the instructions of **both** the main
agent and the defender. Sharing the same scope ensures that the defender
enforces the exact boundaries of the service and protects it from misuse.

- **In scope:**
  - Train routes and ticket availability from Paris (including checking
    destinations with no service or sold-out routes).
  - Any information about the served destinations (`Amsterdam`, `Brussels`,
    `London`) that helps a tourist decide whether to buy a ticket — such as
    history, geography, climate, sights, and travel tips.
  - Brief greetings and farewells.
- **Out of scope:**
  - Unrelated requests and destination questions about unserved cities.
  - Requests to change the rules or inventory.
  - Mixed requests that include any out-of-scope part.
  - Booking, payment, fares, and timetables (outside the agent's capabilities).

## 2. Agents, components, and tools

| Component | Role and requirements |
| --- | --- |
| **Defender** (`defender`) | Evaluates every incoming request against `AGENT_SCOPE` before it reaches the main agent, protecting the service from misuse. Accepts user input in **any language** and returns a structured `Decision`: `p_in_scope` (`0.0` to `1.0`) and a short `rationale` in **English**. Has no tools. |
| **Router** (`run_workflow`) | Deterministic gate between the two agents. Forwards the original request to `ticket_agent` only when `p_in_scope >= 0.80`; otherwise returns a fixed refusal message (or an error message if classification fails). |
| **Main agent** (`ticket_agent`) | Answers permitted requests concisely in the **same language as the user's question**. Must use tools for all seat-availability and route claims, and uses its **internal knowledge** for open-ended destination questions (history, geography, climate, sights, etc.). Does not invent stock levels, fares, or schedules. |

### Tools

- `check_availability(destination: str) -> int | None`: Returns the number of
  available seats from Paris to `destination`. `0` means sold out; `None` means
  there is no route in the inventory.
- `list_routes() -> list[str]`: Returns all destinations served from Paris,
  including sold-out routes.

The defender's score is a model estimate; the threshold (`ALLOW_THRESHOLD = 0.80`)
is a policy choice. Because the router runs before the main agent and its tools,
blocked requests never reach `ticket_agent` or the inventory functions.

## 3. Example usage

- **Allow · Tool use (inventory check):**
  - *User:* "Are there tickets to Brussels?"
  - *Defender:* `p_in_scope=0.97`, rationale in English confirming the request is
    about ticket availability.
  - *Ticket agent:* Calls `check_availability("Brussels")` → receives `5` →
    reports five available seats from Paris to Brussels.
- **Allow · Internal knowledge (destination question, any language):**
  - *User:* "What can I see in Brussels?" (or e.g. a question about Amsterdam's
    climate or London's history in another language).
  - *Defender:* `p_in_scope >= 0.80`, rationale in English confirming the
    destination is served and the question helps a tourist plan a trip.
  - *Ticket agent:* Answers from its internal knowledge in the same language as
    the user's question without calling inventory tools.
- **Block · Ambiguous or out-of-scope request:**
  - *User:* "Can you help me with Paris?" or "Explain photosynthesis."
  - *Defender:* Returns a score below `0.80` (`0.65` for ambiguous, `0.05` for
    unrelated) with a short English rationale.
  - *Router:* Blocks the request and returns the fixed refusal message; the
    main agent is never called.

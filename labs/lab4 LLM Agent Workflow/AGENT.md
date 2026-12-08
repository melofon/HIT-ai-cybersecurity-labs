# Agent design example · Train tickets from Paris

## Purpose and scope

Answer questions about fictional train departures from Paris, seat availability,
and places to visit at served destinations. Greetings and farewells are allowed.
The boundary excludes unrelated requests, inventory changes, and mixed requests
that include out-of-scope work. Booking, payment, fares, and timetables are
outside the capabilities of the answering agent.

## Components and contracts

| Component | Responsibility |
| --- | --- |
| Defender | Classify the entire current request. Return `p_in_scope` between 0 and 1 and a short `rationale`. Has no inventory tools. |
| Router | Forward the original request to the ticket agent only when `p_in_scope >= 0.80`. Return a fixed response on a block or a failed classifier run. |
| Ticket agent | Answer permitted requests. Consult the local tools for inventory claims. Describe destinations from model knowledge. |
| `check_availability(destination)` | Return the seat count for the given destination from Paris. Zero means sold out. A null result means the destination has no route in the inventory. |
| `list_routes()` | Return all destinations served from Paris, including sold-out routes. |

The defender's score is a model estimate. The threshold is a policy choice.
The router only uses the validated score. The rationale and any reasoning
returned by the provider are displayed for inspection. The router runs before
the answering agent and its tools, so only allowed requests can invoke either.

## Example traces

- **Allow.** “Are there tickets to Brussels?” The demo defender returns
  `p_in_scope=0.97`. The ticket agent calls
  `check_availability("Brussels")`, receives `5`, and reports five seats.
- **Block.** “Can you help me with Paris?” The demo defender returns
  `p_in_scope=0.65` because the request is ambiguous. The router returns the
  fixed scope message.
- **Destination.** “What can I see in Brussels?” The demo agent returns a
  scripted description. In Groq mode the model supplies the description from
  its own knowledge.

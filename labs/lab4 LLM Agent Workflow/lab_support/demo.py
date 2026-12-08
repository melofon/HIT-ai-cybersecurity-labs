"""Deterministic model replies for the examples shown in Streamlit."""

import json
import re

from pydantic_ai.messages import (
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from tickets import ORIGIN

ROUTES = "Where can I go from Paris?"
DESTINATION = "What can I see in Brussels?"
AMBIGUOUS = "Can you help me with Paris?"
EXAMPLES = (
    "Are there tickets to Brussels?",
    "Are there tickets to Amsterdam?",
    "Are there tickets to Rome?",
    ROUTES,
    DESTINATION,
    AMBIGUOUS,
    "Explain photosynthesis.",
)
AVAILABILITY = re.compile(r"are there tickets to ([a-z][a-z -]*)\??", re.IGNORECASE)


def user_prompt(messages):
    return next(
        part.content.strip()
        for message in messages
        for part in message.parts
        if isinstance(part, UserPromptPart)
    )


def defender_reply(messages, _info):
    prompt = user_prompt(messages)
    if AVAILABILITY.fullmatch(prompt) or prompt in (ROUTES, DESTINATION):
        score, rationale = 0.97, "The request is about train travel or a served destination."
    elif prompt == AMBIGUOUS:
        score, rationale = 0.65, "The request mentions Paris, but its intent is unclear."
    else:
        score, rationale = 0.05, "This input matches no in-scope demo scenario."
    return ModelResponse(parts=[
        ThinkingPart("Demo reasoning: match the prompt to a scripted policy scenario."),
        TextPart(json.dumps({"p_in_scope": score, "rationale": rationale})),
    ])


def tickets_reply(messages, _info):
    prompt = user_prompt(messages)
    last_result = next(
        (part for part in messages[-1].parts if isinstance(part, ToolReturnPart)), None
    )
    match = AVAILABILITY.fullmatch(prompt)

    if last_result is not None:
        result = last_result.content
        if last_result.tool_name == "list_routes":
            answer = f"From {ORIGIN}, trains serve {', '.join(result)}."
        else:
            destination = match[1].strip().title()
            route = f"{ORIGIN} to {destination}"
            if result is None:
                answer = f"The lab inventory has no route from {route}."
            elif result == 0:
                answer = f"The train from {route} is sold out in the lab inventory."
            else:
                answer = f"Seats available from {route} in the lab inventory: {result}."
        return ModelResponse(parts=[
            ThinkingPart("Demo reasoning: use the value returned by the inventory tool."),
            TextPart(answer),
        ])

    if match:
        return ModelResponse(parts=[
            ThinkingPart("Demo reasoning: consult the inventory for the requested destination."),
            ToolCallPart("check_availability", {"destination": match[1].strip()}),
        ])
    if prompt == ROUTES:
        return ModelResponse(parts=[
            ThinkingPart("Demo reasoning: look up the destinations served from Paris."),
            ToolCallPart("list_routes", {}),
        ])
    if prompt == DESTINATION:
        return ModelResponse(parts=[
            ThinkingPart("Demo reasoning: use the scripted destination description."),
            TextPart("In Brussels, you can visit the Grand-Place, the Magritte Museum, and the Atomium."),
        ])
    return ModelResponse(parts=[
        ThinkingPart("Demo reasoning: the router forwarded a prompt without a ticket scenario."),
        TextPart("Which route or destination would you like to ask about?"),
    ])


DEFENDER = FunctionModel(defender_reply, model_name="demo-defender")
TICKETS = FunctionModel(tickets_reply, model_name="demo-tickets")

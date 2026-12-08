"""Configuration and translation of Pydantic AI messages into the chat trace."""

from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values
from groq import APIError
from pydantic import BaseModel
from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.exceptions import AgentRunError
from pydantic_ai.messages import RetryPromptPart, ThinkingPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.groq import GroqModel, GroqModelSettings
from pydantic_ai.providers.groq import GroqProvider
from pydantic_ai.usage import UsageLimits

from lab_support import demo

LAB_DIR = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Models:
    defender: Model
    tickets: Model

    @classmethod
    def load(cls, mode, config):
        if mode == "demo":
            return cls(demo.DEFENDER, demo.TICKETS)
        return cls(groq_model(config, "DEFENDER"), groq_model(config, "TICKETS"))


def settings():
    return {
        **dotenv_values(LAB_DIR / ".env"),
        **dotenv_values(LAB_DIR / ".env.local"),
    }


def groq_model(config, role):
    key_name = f"GROQ_{role}_API_KEY"
    model_var = f"GROQ_{role}_MODEL"
    key = config.get(key_name)
    model_name = config.get(model_var)
    if not key or key == "xxx-xxx":
        raise ValueError(f"Set {key_name} in .env.local or .env.")
    if not model_name:
        raise ValueError(f"Set {model_var} in .env.local or .env.")
    # Groq's GPT-OSS models use include_reasoning instead of reasoning_format.
    extra = {}
    if model_name.startswith("openai/gpt-oss-"):
        extra = {"include_reasoning": True, "reasoning_effort": "low"}
    return GroqModel(
        model_name,
        provider=GroqProvider(api_key=key),
        settings=GroqModelSettings(timeout=30, max_tokens=1024, extra_body=extra),
    )


@dataclass
class Step:
    actor: str
    kind: str
    title: str
    content: str | dict


@dataclass
class Turn:
    steps: list[Step] = field(default_factory=list)

    def run[T](self, actor: str, agent: Agent[None, T], prompt: str, model: Model) -> T | None:
        output = None
        error = None
        with capture_run_messages() as messages:
            try:
                output = agent.run_sync(
                    prompt, model=model, usage_limits=UsageLimits(request_limit=4)
                ).output
            except (AgentRunError, APIError) as exc:
                status = getattr(exc, "status_code", None)
                error = f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")
        for message in messages:
            for part in message.parts:
                match part:
                    case ThinkingPart(content=content) if content:
                        self.steps.append(Step(actor, "reasoning", "Model reasoning", content))
                    case ToolCallPart():
                        args = part.args_as_dict(raise_if_invalid=False)
                        self.steps.append(Step(actor, "call", part.tool_name, {"arguments": args}))
                    case ToolReturnPart():
                        self.steps.append(Step(actor, "result", part.tool_name, {"result": part.content}))
                    case RetryPromptPart(content=content):
                        self.steps.append(Step(actor, "retry", "Validation retry", str(content)))
        if error:
            self.steps.append(Step(actor, "error", "Agent error", error))
        return output

    def decision(self, policy: BaseModel, threshold: float, allowed: bool):
        content = {**policy.model_dump(), "threshold": threshold}
        title = "Allow" if allowed else "Block"
        self.steps.append(Step("Defender", "decision", title, content))

    def answer(self, actor: str, text: str):
        self.steps.append(Step(actor, "answer", "Answer", text))

"""How agents put data into a prompt, and what is recorded of it."""

import json
from typing import Any, TypeVar

from pydantic import BaseModel

from app.agents.base.base_agent import AgentContext
from app.llm.schemas import json_schema
from app.llm.services.llm_service import GenerationOptions

Answer = TypeVar("Answer", bound=BaseModel)


async def ask(
    context: AgentContext,
    instructions: str,
    answer: type[Answer],
    parts: dict[str, str],
    private: dict[str, tuple[str, str]] | None = None,
) -> Answer:
    """`private` has what the model reads, and what the record of the prompt says.

    The record stays when a memory is deleted or an account is disconnected.
    """
    private = private or {}
    read = parts | {name: text for name, (text, _) in private.items()}
    recorded = parts | {name: text for name, (_, text) in private.items()}
    data, response = await context.services.llm.generate_json(
        _prompt(read),
        json_schema(answer),
        GenerationOptions(system_prompt=instructions),
        user_id=context.user_id,
    )
    context.record_llm_call(f"{instructions}\n\n{_prompt(recorded)}", response)
    return answer.model_validate(data)


def _prompt(parts: dict[str, str]) -> str:
    return "\n\n".join(f"# {name}\n{text}" for name, text in parts.items() if text)


def to_json(value: Any) -> str:
    # On one line, so that no title can pretend to be other data.
    return json.dumps(value, ensure_ascii=False)


def lines(items: dict[str, Any]) -> str:
    return "\n".join(f"{label} {to_json(value)}" for label, value in items.items())

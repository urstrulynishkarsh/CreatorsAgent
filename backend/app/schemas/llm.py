"""Bodies of the language model requests and responses."""

from typing import Annotated, Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import AfterValidator, BaseModel, Field

from app.llm.schemas import LLMResponse
from app.llm.services.llm_service import GenerationOptions

MAX_PROMPT_LENGTH = 50_000
MAX_SCHEMA_NODES = 500
MAX_SCHEMA_DEPTH = 20
# Checking an answer against these can take practically forever, or load other URLs.
FORBIDDEN_KEYWORDS = {"$ref", "$dynamicRef", "pattern", "patternProperties"}


def check_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Accept only schemas that are valid, and safe to use although a client sent them."""
    nodes = 0

    def check(item: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_SCHEMA_NODES or depth > MAX_SCHEMA_DEPTH:
            raise ValueError("The schema is too large")
        if isinstance(item, dict):
            for key, child in item.items():
                # A property may have such a name. Its value is then a schema.
                if key in FORBIDDEN_KEYWORDS and (
                    key == "patternProperties" or not isinstance(child, dict)
                ):
                    raise ValueError(f"The schema must not use {key}")
                check(child, depth + 1)
        elif isinstance(item, list):
            for child in item:
                check(child, depth + 1)

    check(schema, 0)
    if schema.get("type") != "object":
        raise ValueError('The schema must have "type": "object"')
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ValueError("This is not a valid JSON Schema") from None
    return schema


class GenerateRequest(GenerationOptions):
    """Without `model`, `LLM_MODEL` is used. `LLM_MAX_OUTPUT_TOKENS` is the upper limit
    of `max_output_tokens`, also for models that think before they answer."""

    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_LENGTH)
    system_prompt: str | None = Field(default=None, max_length=10_000)
    model: str | None = Field(default=None, pattern=r"^[\w.:/@-]{1,200}$")

    def options(self) -> GenerationOptions:
        return GenerationOptions(
            **self.model_dump(include=set(GenerationOptions.model_fields))
        )


class GenerateJSONRequest(GenerateRequest):
    json_schema: Annotated[dict[str, Any], AfterValidator(check_schema)] = Field(
        description="A JSON Schema of type object, without $ref and pattern",
        examples=[
            {
                "type": "object",
                "properties": {"titles": {"type": "array", "items": {"type": "string"}}},
                "required": ["titles"],
            }
        ],
    )


class GenerateJSONResponse(BaseModel):
    data: dict[str, Any]
    response: LLMResponse


class ModelInfo(BaseModel):
    name: str
    allowed: bool = Field(description="Whether requests may use it")


class ModelsResponse(BaseModel):
    provider: str
    default_model: str | None
    models: list[ModelInfo]


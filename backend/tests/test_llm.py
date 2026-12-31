"""The language model layer, with imitated providers. Nothing here uses the network."""

import asyncio
import json
import logging
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.llm import exceptions
from app.llm.factory import create_provider, provider_class
from app.llm.schemas import FinishReason, LLMResponse, Message, json_schema
from app.llm.services import llm_service as service_module
from app.llm.services.llm_service import GenerationOptions, LLMService
from app.logging_config import configure_logging
from app.schemas.llm import GenerateJSONRequest
from app.schemas.research import TrendAnalysis
from tests.llm import (
    KEY,
    MODEL,
    PROVIDERS,
    SCHEMA,
    FakeProvider,
    failure,
    llm_service,
    llm_settings,
)

PROMPT = "a private prompt"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_module, "RETRY_DELAY_SECONDS", 0)


@pytest.fixture(params=PROVIDERS)
def fake(request: pytest.FixtureRequest) -> FakeProvider:
    return FakeProvider(request.param)


@pytest.fixture
def service(fake: FakeProvider) -> LLMService:
    return llm_service(fake.name, fake)


def generate(service: LLMService, **options: Any) -> LLMResponse:
    return asyncio.run(service.generate_text(PROMPT, GenerationOptions(**options)))


async def read_stream(service: LLMService) -> tuple[list[str], LLMResponse | None]:
    pieces, final = [], None
    async for chunk in await service.generate_stream(PROMPT):
        if chunk.final:
            final = chunk.final
        else:
            pieces.append(chunk.text)
    return pieces, final


# Factory and settings


def test_factory_creates_the_configured_provider() -> None:
    for name in PROVIDERS:
        provider = create_provider(llm_settings(name), httpx2.AsyncClient())
        assert provider.name == name
        assert type(provider) is provider_class(name)
    with pytest.raises(ValueError, match="Unknown"):
        provider_class("other")


@pytest.mark.parametrize(
    "values",
    [
        {"llm_provider": "other"},
        {"ollama_base_url": "file:///etc/passwd"},
        {"ollama_base_url": "localhost:11434"},
        {"ollama_base_url": "http://user:secret@localhost"},
        {"openai_base_url": "http://example.com/v1"},
        {"llm_timeout_seconds": 0},
        {"llm_max_retries": -1},
        {"llm_pricing": {"m": {"input": -1, "output": 1}}},
        {"llm_pricing": {"m": {"input": 1}}},
    ],
    ids=str,
)
def test_invalid_settings_are_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **values)
    assert "secret" not in str(error.value)


def test_settings_are_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_ALLOWED_MODELS", '["b"]')
    monkeypatch.setenv("LLM_PRICING", '{"a": {"input": 0.1, "output": 2}}')
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    settings = Settings(_env_file=None)

    assert (settings.llm_provider, settings.llm_allowed_models) == ("openai", ["b"])
    assert settings.llm_pricing["a"].input == Decimal("0.1")
    assert KEY not in repr(settings)


@pytest.mark.parametrize("name", ["openai", "gemini"])
def test_a_missing_key_is_reported_without_a_request(name: str) -> None:
    fake = FakeProvider(name)
    service = llm_service(name, fake, **{f"{name}_api_key": SecretStr("")})

    with pytest.raises(exceptions.LLMNotConfiguredError):
        generate(service)
    health = asyncio.run(service.check_provider_health())
    assert (health.available, health.model_available) == (False, None)
    assert fake.requests == []


def test_a_missing_model_is_reported(fake: FakeProvider) -> None:
    service = llm_service(fake.name, fake, llm_model="")
    with pytest.raises(exceptions.LLMNotConfiguredError):
        generate(service)
    assert not asyncio.run(service.check_provider_health()).available


# Generation


def test_text_and_details_are_returned(
    service: LLMService, fake: FakeProvider
) -> None:
    response = generate(service)

    assert response.text == "Hello there"
    assert (response.provider, response.model) == (fake.name, "test-model-exact")
    assert response.usage.model_dump() == {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
    }
    assert response.finish_reason == FinishReason.STOP
    assert response.duration_ms >= 0
    assert response.request_id
    expected_id = None if fake.name == "ollama" else "provider-id"
    assert response.provider_request_id == expected_id


def test_parameters_reach_the_provider(fake: FakeProvider) -> None:
    service = llm_service(fake.name, fake, llm_allowed_models=["another-model"])
    messages = [
        Message(role="user", content="one"),
        Message(role="assistant", content="two"),
        Message(role="user", content="three"),
    ]
    options = GenerationOptions(
        system_prompt="Be brief",
        model="another-model",
        temperature=0.3,
        max_output_tokens=50,
    )
    asyncio.run(service.generate_text(messages, options))
    body, request = fake.body, fake.requests[-1]

    if fake.name == "gemini":
        assert "another-model:generateContent" in request.url.path
        assert request.headers["x-goog-api-key"] == KEY
        assert body["systemInstruction"]["parts"] == [{"text": "Be brief"}]
        assert [item["role"] for item in body["contents"]] == ["user", "model", "user"]
        assert body["generationConfig"] == {"temperature": 0.3, "maxOutputTokens": 50}
        return
    assert body["model"] == "another-model"
    assert [(item["role"], item["content"]) for item in body["messages"]] == [
        ("system", "Be brief"),
        ("user", "one"),
        ("assistant", "two"),
        ("user", "three"),
    ]
    if fake.name == "openai":
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert (body["temperature"], body["max_completion_tokens"]) == (0.3, 50)
    else:
        assert str(request.url) == "http://ollama.test:11434/api/chat"
        assert body["options"] == {"temperature": 0.3, "num_predict": 50}


def test_unset_temperature_is_not_sent_and_output_is_always_limited(
    service: LLMService, fake: FakeProvider
) -> None:
    generate(service, max_output_tokens=10**9)

    assert "temperature" not in json.dumps(fake.body)
    assert "1000" in json.dumps(fake.body)  # llm_max_output_tokens


def test_other_models_are_refused_without_a_request(
    service: LLMService, fake: FakeProvider
) -> None:
    with pytest.raises(exceptions.LLMModelNotAllowedError):
        generate(service, model="expensive-model")
    assert fake.requests == []


def test_missing_usage_is_unknown_and_not_zero(
    service: LLMService, fake: FakeProvider
) -> None:
    fake.has_usage = False
    assert generate(service).usage is None


@pytest.mark.parametrize(
    ("finish", "expected"),
    [("length", FinishReason.LENGTH), ("content_filter", FinishReason.CONTENT_FILTER)],
)
def test_finish_reasons(finish: str, expected: FinishReason, fake: FakeProvider) -> None:
    fake.finish = finish
    if (fake.name, finish) == ("ollama", "content_filter"):
        expected = FinishReason.OTHER  # Ollama has no filter.
    assert generate(llm_service(fake.name, fake)).finish_reason == expected


def test_a_blocked_gemini_prompt_gives_empty_text() -> None:
    fake = FakeProvider("gemini")
    fake.replies = [
        httpx2.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
    ]
    response = generate(llm_service("gemini", fake))
    assert (response.text, response.finish_reason) == ("", FinishReason.CONTENT_FILTER)


# JSON


def test_json_is_parsed_and_the_schema_is_sent(
    service: LLMService, fake: FakeProvider
) -> None:
    fake.text = '{"title": "Dal"}'
    data, response = asyncio.run(service.generate_json(PROMPT, SCHEMA))

    assert data == {"title": "Dal"}
    assert response.usage.total_tokens == 15
    body = fake.body
    if fake.name == "openai":
        assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    elif fake.name == "gemini":
        assert body["generationConfig"]["responseMimeType"] == "application/json"
        assert body["generationConfig"]["responseJsonSchema"] == SCHEMA
    else:
        assert body["format"] == SCHEMA


@pytest.mark.parametrize("text", ["", "not JSON", '{"title": "cut o', '{"title": 5}', "{}"])
def test_unusable_json_is_an_error_but_still_counted(
    service: LLMService,
    fake: FakeProvider,
    text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake.text = text
    with caplog.at_level(logging.INFO):
        with pytest.raises(exceptions.LLMInvalidOutputError):
            asyncio.run(service.generate_json(PROMPT, SCHEMA))
    assert len(fake.requests) == 1
    assert "LLM usage" in caplog.messages


def test_json_that_was_cut_off_is_told_apart(fake: FakeProvider) -> None:
    fake.text, fake.finish = '{"title": "Lent', "length"
    with pytest.raises(exceptions.LLMOutputTooLongError):
        asyncio.run(llm_service(fake.name, fake).generate_json("Hi", SCHEMA))


COMPATIBLE = {"openai_base_url": "https://llm.test/v1"}


def json_formats(fake: FakeProvider) -> list[str | None]:
    bodies = [json.loads(request.content) for request in fake.requests]
    return [body.get("response_format", {}).get("type") for body in bodies]


@pytest.mark.parametrize("status", [400, 422])
@pytest.mark.parametrize(
    ("refusals", "formats"),
    [
        (0, ["json_schema"]),
        (1, ["json_schema", "json_object"]),
        (2, ["json_schema", "json_object", None]),
    ],
)
def test_compatible_services_may_refuse_json_formats(
    status: int, refusals: int, formats: list[str | None]
) -> None:
    fake = FakeProvider("openai")
    fake.text = '{"title": "Dal"}'
    fake.replies = [failure(status) for _ in range(refusals)]
    service = llm_service("openai", fake, **COMPATIBLE)
    options = GenerationOptions(system_prompt="Be brief.")
    data, _ = asyncio.run(service.generate_json(PROMPT, SCHEMA, options))

    assert data == {"title": "Dal"}
    assert json_formats(fake) == formats
    for request in fake.requests:
        system, user = json.loads(request.content)["messages"]
        assert system["content"].startswith("Be brief.")
        assert json.dumps(SCHEMA) in system["content"]
        assert user == {"role": "user", "content": PROMPT}


def test_a_request_refused_in_every_json_format_is_an_error() -> None:
    fake = FakeProvider("openai")
    fake.replies = [failure(400, "first"), failure(422, "second"), failure(400, "third")]
    service = llm_service("openai", fake, **COMPATIBLE)
    with pytest.raises(exceptions.LLMInvalidRequestError) as error:
        asyncio.run(service.generate_json(PROMPT, SCHEMA))
    assert len(fake.requests) == 3
    assert error.value.provider_code == "first"


def test_other_failures_do_not_change_the_json_format() -> None:
    fake = FakeProvider("openai")
    fake.text = '{"title": "Dal"}'
    fake.replies = [failure(503)]
    service = llm_service("openai", fake, **COMPATIBLE)
    asyncio.run(service.generate_json(PROMPT, SCHEMA))
    assert json_formats(fake) == ["json_schema", "json_schema"]

    fake.requests.clear()
    fake.replies = [failure(401)]
    with pytest.raises(exceptions.LLMAccountError):
        asyncio.run(service.generate_json(PROMPT, SCHEMA))
    assert len(fake.requests) == 1


@pytest.mark.parametrize("text", ["Sure!", '{"title": 5}', "```json\n{}\n```"])
def test_fallback_answers_are_checked_and_not_paid_for_twice(text: str) -> None:
    fake = FakeProvider("openai")
    fake.text = text
    fake.replies = [failure(400)]
    service = llm_service("openai", fake, **COMPATIBLE)
    with pytest.raises(exceptions.LLMInvalidOutputError):
        asyncio.run(service.generate_json(PROMPT, SCHEMA))
    assert json_formats(fake) == ["json_schema", "json_object"]


def test_openai_itself_gets_no_fallback() -> None:
    fake = FakeProvider("openai")
    fake.replies = [failure(400)]
    with pytest.raises(exceptions.LLMInvalidRequestError):
        asyncio.run(llm_service("openai", fake).generate_json(PROMPT, SCHEMA))
    assert json_formats(fake) == ["json_schema"]
    assert [message["role"] for message in fake.body["messages"]] == ["user"]


@pytest.mark.parametrize("fence", ["```json", "```JSON", "```"])
def test_json_in_a_code_block_is_read(fence: str) -> None:
    fake = FakeProvider("openai")
    fake.text = f'\n{fence}\n{{"title": "Use ``` here"}}\n```\n'
    service = llm_service("openai", fake, **COMPATIBLE)
    data, _ = asyncio.run(service.generate_json(PROMPT, SCHEMA))
    assert data == {"title": "Use ``` here"}


def test_a_refused_json_request_is_logged_without_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeProvider("openai")
    fake.text = '{"title": "private answer"}'
    fake.replies = [failure(400)]
    with caplog.at_level(logging.INFO):
        service = llm_service("openai", fake, **COMPATIBLE)
        asyncio.run(service.generate_json("private prompt", SCHEMA))
    [record] = [item for item in caplog.records if "refused" in item.message]
    assert (record.response_format, record.provider_status) == ("json_schema", 400)
    logged = str([vars(item) for item in caplog.records])
    for secret in ("private", KEY, "PROVIDER DETAIL"):
        assert secret not in logged


def test_a_schema_from_a_model_has_no_references() -> None:
    schema = json_schema(TrendAnalysis)

    assert "$ref" not in json.dumps(schema)
    assert "$defs" not in schema
    trend = schema["properties"]["trends"]["items"]
    assert set(trend["required"]) == {"topic", "description", "evidence"}
    assert trend["additionalProperties"] is False


def test_a_schema_cannot_load_other_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        pytest.fail("A URL was requested")

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    fake = FakeProvider("openai")
    fake.text = "{}"
    schema = {"type": "object", "$ref": "http://169.254.169.254/latest"}
    with pytest.raises(exceptions.LLMInvalidOutputError):
        asyncio.run(llm_service("openai", fake).generate_json(PROMPT, schema))


def deep_schema(levels: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object"}
    for _ in range(levels):
        schema = {"type": "object", "properties": {"a": schema}}
    return schema


@pytest.mark.parametrize(
    "schema",
    [
        {},
        {"type": "string"},
        {"type": "object", "properties": {"a": {"type": "no-such-type"}}},
        {"type": "object", "properties": {"a": {"$ref": "http://example.com"}}},
        {"type": "object", "properties": {"a": {"$ref": "#"}}},
        {"type": "object", "properties": {"a": {"pattern": "(a+)+$"}}},
        {"type": "object", "patternProperties": {"(a+)+$": {}}},
        {"type": "object", "properties": {str(n): {} for n in range(600)}},
        deep_schema(50),
        deep_schema(900),
    ],
)
def test_unsafe_schemas_from_clients_are_refused(schema: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        GenerateJSONRequest(prompt="x", json_schema=schema)


def test_properties_may_be_named_like_keywords() -> None:
    schema = {"type": "object", "properties": {"pattern": {"type": "string"}}}
    assert GenerateJSONRequest(prompt="x", json_schema=schema).json_schema == schema


# Streaming


def test_stream_gives_pieces_and_then_everything(
    service: LLMService, fake: FakeProvider
) -> None:
    pieces, final = asyncio.run(read_stream(service))

    assert pieces == ["Hello", " there"]
    assert final.text == "Hello there"
    assert (final.usage.total_tokens, final.finish_reason) == (15, FinishReason.STOP)
    assert final.model == "test-model-exact"


def test_stream_is_retried_only_before_the_first_piece(
    service: LLMService, fake: FakeProvider
) -> None:
    fake.replies = [failure(503)]
    pieces, _ = asyncio.run(read_stream(service))
    assert (pieces, len(fake.requests)) == (["Hello", " there"], 2)


def test_a_broken_stream_is_an_error_with_unknown_usage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeProvider("ollama")
    piece = fake._answer("Hel", last=False)
    fake.replies = [fake.stream_reply(piece, {"error": "PROVIDER DETAIL"})]
    received = []

    async def work() -> None:
        service = llm_service("ollama", fake)
        async for chunk in await service.generate_stream(PROMPT):
            received.append(chunk.text)

    with caplog.at_level(logging.INFO):
        with pytest.raises(exceptions.LLMUnavailableError):
            asyncio.run(work())
    assert received == ["Hel"]
    assert len(fake.requests) == 1
    [usage] = [record for record in caplog.records if record.message == "LLM usage"]
    assert (usage.usage_available, usage.total_tokens) == (False, None)


def test_leaving_a_stream_early_closes_it_and_records_it(
    fake: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    async def work() -> None:
        chunks = await llm_service(fake.name, fake).generate_stream(PROMPT)
        await anext(chunks)
        await chunks.aclose()

    with caplog.at_level(logging.INFO):
        asyncio.run(work())
    [usage] = [record for record in caplog.records if record.message == "LLM usage"]
    assert usage.usage_available is False


# Failures


@pytest.mark.parametrize(
    ("status", "code", "expected", "requests"),
    [
        (400, "x", exceptions.LLMInvalidRequestError, 1),
        (401, "x", exceptions.LLMAccountError, 1),
        (403, "x", exceptions.LLMAccountError, 1),
        (404, "x", exceptions.LLMModelNotFoundError, 1),
        (429, "x", exceptions.LLMRateLimitError, 3),
        (500, "x", exceptions.LLMUnavailableError, 3),
        (503, "x", exceptions.LLMUnavailableError, 3),
    ],
)
def test_only_temporary_failures_are_retried(
    service: LLMService,
    fake: FakeProvider,
    status: int,
    code: str,
    expected: type[Exception],
    requests: int,
) -> None:
    fake.replies = [failure(status, code) for _ in range(5)]
    with pytest.raises(expected) as error:
        generate(service)
    assert len(fake.requests) == requests
    assert "PROVIDER DETAIL" not in str(error.value)


def test_a_retry_can_succeed(service: LLMService, fake: FakeProvider) -> None:
    fake.replies = [failure(500), httpx2.ConnectError("refused")]
    assert generate(service).text == "Hello there"
    assert len(fake.requests) == 3


def test_special_cases_that_must_not_be_retried() -> None:
    no_credit = FakeProvider("openai")
    no_credit.replies = [failure(429, "insufficient_quota")]
    wrong_key = FakeProvider("gemini")
    details = [{"reason": "API_KEY_INVALID"}]
    wrong_key.replies = [
        httpx2.Response(400, json={"error": {"code": 400, "details": details}})
    ]
    for fake in (no_credit, wrong_key):
        with pytest.raises(exceptions.LLMAccountError):
            generate(llm_service(fake.name, fake))
        assert len(fake.requests) == 1


def test_a_long_requested_wait_is_not_waited_for() -> None:
    fake = FakeProvider("openai")
    fake.replies = [failure(429, **{"Retry-After": "3600"})]
    with pytest.raises(exceptions.LLMRateLimitError):
        generate(llm_service("openai", fake))
    assert len(fake.requests) == 1


def test_no_connection(service: LLMService, fake: FakeProvider) -> None:
    fake.replies = [httpx2.ConnectError("refused") for _ in range(3)]
    with pytest.raises(exceptions.LLMUnavailableError):
        generate(service)

    fake.replies = [httpx2.ConnectTimeout("slow")]
    health = asyncio.run(service.check_provider_health())
    assert (health.available, health.model_available) == (False, None)


def test_a_slow_provider_is_given_up_on_and_not_retried(fake: FakeProvider) -> None:
    async def too_slow(_: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        raise AssertionError

    service = llm_service(fake.name, fake, llm_timeout_seconds=1)
    for call in (service.generate_text, service.generate_stream):
        fake.requests.clear()
        fake.replies = [too_slow]
        with pytest.raises(exceptions.LLMTimeoutError):
            asyncio.run(call(PROMPT))
        assert len(fake.requests) == 1


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, json={"unexpected": True}),
        httpx2.Response(200, json=[]),
        httpx2.Response(200, text="<html>Login</html>"),
        httpx2.Response(302, headers={"Location": "http://169.254.169.254/"}),
    ],
    ids=["other fields", "list", "HTML", "redirect"],
)
def test_strange_answers_do_not_crash_and_redirects_are_not_followed(
    answer: httpx2.Response, fake: FakeProvider
) -> None:
    fake.replies = [answer]
    try:
        response = generate(llm_service(fake.name, fake, llm_max_retries=0))
    except exceptions.LLMError:
        pass
    else:  # The Gemini SDK reads unknown fields as an answer without text.
        assert (fake.name, response.text, response.usage) == ("gemini", "", None)
    assert len(fake.requests) == 1


# Models and health


def test_models_are_listed_and_checked(service: LLMService, fake: FakeProvider) -> None:
    assert asyncio.run(service.list_models()) == ["another-model", MODEL]
    assert asyncio.run(service.check_provider_health()).model_available is True
    fake.models = []
    health = asyncio.run(service.check_provider_health())
    assert (health.available, health.model_available) == (True, False)


def test_ollama_model_without_a_tag_means_latest() -> None:
    fake = FakeProvider("ollama")
    fake.models = ["llama:latest", "qwen:1b"]

    def available(model: str) -> bool | None:
        service = llm_service("ollama", fake, llm_model=model)
        return asyncio.run(service.check_provider_health()).model_available

    assert available("llama") and available("llama:latest") and available("qwen:1b")
    assert not available("qwen")


# Tracking and logs


def test_usage_is_recorded_with_a_cost_only_when_the_price_is_known(
    fake: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    pricing = {MODEL: {"input": "0.10", "output": "2"}}
    with caplog.at_level(logging.INFO):
        priced = generate(llm_service(fake.name, fake, llm_pricing=pricing))
        unpriced = generate(llm_service(fake.name, fake))
        fake.has_usage = False
        uncounted = generate(llm_service(fake.name, fake, llm_pricing=pricing))

    # (10 * 0.10 + 5 * 2) / 1,000,000
    assert priced.estimated_cost_usd == Decimal("0.000011")
    assert unpriced.estimated_cost_usd is None
    assert uncounted.estimated_cost_usd is None
    records = [record for record in caplog.records if record.message == "LLM usage"]
    first, _, last = records
    assert (first.provider, first.model) == (fake.name, "test-model-exact")
    assert (first.input_tokens, first.output_tokens, first.total_tokens) == (10, 5, 15)
    assert first.estimated_cost_usd == priced.estimated_cost_usd
    assert first.request_id == priced.request_id
    assert first.duration_ms == priced.duration_ms
    assert (last.usage_available, last.total_tokens) == (False, None)


def test_prompts_answers_and_keys_are_never_logged(
    fake: FakeProvider,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging("DEBUG")
        service = llm_service(fake.name, fake)
        fake.replies = [failure(500)]
        generate(service, system_prompt="private system prompt")
        asyncio.run(read_stream(service))
        fake.text = "private answer"
        with pytest.raises(exceptions.LLMInvalidOutputError):
            asyncio.run(service.generate_json(PROMPT, SCHEMA))
        fake.replies = [failure(400)]
        with pytest.raises(exceptions.LLMInvalidRequestError):
            generate(service)
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)

    logged = capsys.readouterr().err
    assert "LLM usage" in logged and "LLM request failed" in logged
    for secret in ("private", "Hello", KEY, "PROVIDER DETAIL"):
        assert secret not in logged

"""Imitates the HTTP APIs of the model providers.

Only the network is replaced: the real SDKs build the requests and read the answers.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2
from pydantic import SecretStr

from app.config import Settings
from app.llm.services.llm_service import LLMService

PROVIDERS = ("openai", "gemini", "ollama")
KEY = "provider-key-that-must-stay-secret"
MODEL = "test-model"
SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
}


class FakeProvider:
    """Answers every request, and remembers it. Set `replies` to change the answers."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.text = "Hello there"
        self.finish = "stop"
        self.has_usage = True
        self.models = [MODEL, "another-model"]
        self.requests: list[httpx2.Request] = []
        # Used first, one for each request: a response, an exception, or a function.
        self.replies: list[Any] = []

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return await reply(request) if callable(reply) else reply
        if request.method == "GET":
            return httpx2.Response(200, json=self._model_list())
        if self.is_stream(request):
            return self.stream_reply(*self._pieces())
        return httpx2.Response(200, json=self._answer(self.text, last=True))

    @property
    def body(self) -> dict[str, Any]:
        """The last request."""
        return json.loads(self.requests[-1].content)

    def is_stream(self, request: httpx2.Request) -> bool:
        return "stream" in request.url.path.lower() or bool(
            json.loads(request.content).get("stream")
        )

    def stream_reply(self, *pieces: dict[str, Any]) -> httpx2.Response:
        if self.name == "ollama":
            return httpx2.Response(
                200, text="".join(json.dumps(piece) + "\n" for piece in pieces)
            )
        lines = [f"data: {json.dumps(piece)}\n\n" for piece in pieces]
        if self.name == "openai":
            lines.append("data: [DONE]\n\n")
        return httpx2.Response(
            200, text="".join(lines), headers={"Content-Type": "text/event-stream"}
        )

    def _pieces(self) -> list[dict[str, Any]]:
        half = len(self.text) // 2
        pieces = [
            self._answer(self.text[:half], last=False, stream=True),
            self._answer(self.text[half:], last=True, stream=True),
        ]
        if self.name == "openai":  # Sends the usage separately, without choices.
            usage = pieces[1].pop("usage", None)
            pieces.append(pieces[1] | {"choices": [], "usage": usage})
        return pieces

    def _answer(
        self, text: str, *, last: bool, stream: bool = False
    ) -> dict[str, Any]:
        counted = last and self.has_usage
        if self.name == "openai":
            answer: dict[str, Any] = {
                "id": "provider-id",
                "object": "chat.completion",
                "created": 1,
                "model": "test-model-exact",
                "choices": [
                    {
                        "index": 0,
                        "delta" if stream else "message": {
                            "role": "assistant",
                            "content": text,
                        },
                        "finish_reason": self.finish if last else None,
                    }
                ],
            }
            if counted:
                answer["usage"] = {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                }
            return answer
        if self.name == "gemini":
            finish = {"stop": "STOP", "length": "MAX_TOKENS"}.get(self.finish, "SAFETY")
            candidate: dict[str, Any] = {
                "content": {"role": "model", "parts": [{"text": text}]}
            }
            if last:
                candidate["finishReason"] = finish
            answer = {
                "candidates": [candidate],
                "modelVersion": "test-model-exact",
                "responseId": "provider-id",
            }
            if counted:
                answer["usageMetadata"] = {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 2,
                    "thoughtsTokenCount": 3,
                    "totalTokenCount": 15,
                }
            return answer
        answer = {
            "model": "test-model-exact",
            "message": {"role": "assistant", "content": text},
            "done": last,
        }
        if last:
            answer["done_reason"] = self.finish
        if counted:
            answer |= {"prompt_eval_count": 10, "eval_count": 5}
        return answer

    def _model_list(self) -> dict[str, Any]:
        if self.name == "openai":
            data = [
                {"id": name, "object": "model", "created": 1, "owned_by": "x"}
                for name in self.models
            ]
            return {"object": "list", "data": data}
        if self.name == "gemini":
            text = ["generateContent"]
            models = [
                {"name": f"models/{name}", "supportedGenerationMethods": text}
                for name in self.models
            ]
            only_embeds = ["embedContent"]
            models.append(
                {"name": "models/e", "supportedGenerationMethods": only_embeds}
            )
            return {"models": models}
        return {"models": [{"name": name} for name in self.models]}


def failure(status: int, code: str = "x", **headers: str) -> httpx2.Response:
    """An error in a form that all three clients can read."""
    error = {"code": code, "status": code, "message": "PROVIDER DETAIL"}
    return httpx2.Response(status, json={"error": error}, headers=headers)


def llm_settings(provider: str, **values: Any) -> Settings:
    defaults: dict[str, Any] = {
        "app_env": "test",
        "jwt_secret_key": SecretStr("k" * 32),
        "llm_provider": provider,
        "llm_model": MODEL,
        "llm_allowed_models": [],
        "llm_pricing": {},
        "llm_max_retries": 2,
        "llm_max_output_tokens": 1000,
        "llm_timeout_seconds": 5,
        "openai_api_key": SecretStr(KEY),
        "gemini_api_key": SecretStr(KEY),
        "openai_base_url": "https://api.openai.com/v1",
        "ollama_base_url": "http://ollama.test:11434",
    }
    return Settings(_env_file=None, **defaults | values)


def llm_service(
    provider: str, handler: Callable[..., Any], **values: Any
) -> LLMService:
    return LLMService(
        llm_settings(provider, **values),
        client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )

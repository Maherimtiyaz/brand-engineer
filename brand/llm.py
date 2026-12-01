"""One small client for every LLM call, with validated JSON output.

Any OpenAI-compatible endpoint works (Ollama, LM Studio, vLLM, OpenAI, ...).
`complete_json` asks the server for schema-constrained JSON, falls back to
plain JSON mode for servers that don't support schemas, validates the reply
with Pydantic, and retries once with the validation error if it's malformed.
"""
from __future__ import annotations

import json
import re
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from brand.config import LLMConfig, llm_config

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class JSONLLM(Protocol):
    """Anything that can turn a prompt into a validated Pydantic object.

    Tests pass a fake that implements this; production uses LLMClient.
    """

    model_name: str

    def complete_json(self, system: str, user: str, model_cls: type[T], temperature: float | None = None) -> T: ...


def extract_json(text: str) -> str:
    """Pull the JSON object out of a reply that may include fences or chatter."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    if text.startswith("{") or text.startswith("["):
        return text
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


class LLMClient:
    def __init__(self, role: str = "strong", config: LLMConfig | None = None, client=None):
        self.config = config or llm_config(role)
        if not self.config.configured:
            raise LLMError(
                f"No model configured for the '{role}' role. Set LLM_MODEL (or LLM_{role.upper()}_MODEL) in .env."
            )
        if client is None:
            from openai import OpenAI

            client = OpenAI(api_key=self.config.api_key, base_url=self.config.base_url, timeout=300)
        self.client = client
        self.model_name = self.config.model or ""
        # "schema" -> "json_object" -> "none": downgraded once if the server refuses.
        self._mode = "schema"

    def _create(self, messages: list[dict], model_cls: type[BaseModel], temperature: float) -> str:
        from openai import BadRequestError, UnprocessableEntityError

        while True:
            kwargs: dict = {"model": self.model_name, "messages": messages, "temperature": temperature}
            if self._mode == "schema":
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": model_cls.__name__, "schema": model_cls.model_json_schema()},
                }
            elif self._mode == "json_object":
                kwargs["response_format"] = {"type": "json_object"}
            try:
                resp = self.client.chat.completions.create(**kwargs)
            except (BadRequestError, UnprocessableEntityError):
                if self._mode == "schema":
                    self._mode = "json_object"
                    continue
                if self._mode == "json_object":
                    self._mode = "none"
                    continue
                raise
            return resp.choices[0].message.content or ""

    def complete_json(self, system: str, user: str, model_cls: type[T], temperature: float | None = None) -> T:
        from openai import APIConnectionError

        temp = self.config.temperature if temperature is None else temperature
        schema_hint = json.dumps(model_cls.model_json_schema(), ensure_ascii=False)
        messages = [
            {"role": "system", "content": system + "\n\nReply with only a JSON object matching this schema:\n" + schema_hint},
            {"role": "user", "content": user},
        ]
        last_error = ""
        for _ in range(2):
            try:
                raw = self._create(messages, model_cls, temp)
            except APIConnectionError as e:
                raise LLMError(
                    f"Can't reach {self.config.base_url}. Is Ollama (or your LLM server) running? ({e})"
                ) from e
            try:
                return model_cls.model_validate_json(extract_json(raw))
            except ValidationError as e:
                last_error = str(e)
                messages = messages + [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"That JSON was invalid:\n{last_error}\nReturn the corrected JSON only."},
                ]
        raise LLMError(f"{self.model_name} returned invalid JSON twice. Last error:\n{last_error}")

    def ping(self) -> str:
        """Cheap reachability check used by `brand doctor`."""
        resp = self.client.chat.completions.create(
            model=self.model_name, messages=[{"role": "user", "content": "Reply with: ok"}], max_tokens=5
        )
        return (resp.choices[0].message.content or "").strip()

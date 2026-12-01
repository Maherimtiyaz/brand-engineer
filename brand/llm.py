"""One small client for every LLM call, with validated JSON output.

Any OpenAI-compatible endpoint works (Ollama, LM Studio, vLLM, OpenAI, ...).

`complete_json`:
  1. asks the server for schema-constrained JSON ("schema" mode),
  2. falls back to plain JSON mode, then to no format, if the server refuses
     a mode OR the model runs into the output cap without finishing (local
     models in constrained mode sometimes emit whitespace forever),
  3. validates the reply with Pydantic and retries once with the error.

Every request has an output cap (max_tokens) and a timeout, and the OpenAI
client's own silent retries are off, so a stuck call fails once, clearly.
"""
from __future__ import annotations

import json
import re
import time
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from brand.config import LLMConfig, llm_config

T = TypeVar("T", bound=BaseModel)

MODES = ("schema", "json_object", "none")


class LLMError(RuntimeError):
    pass


class LLMUnreachable(LLMError):
    """The server isn't answering at all. Stop the run."""


class LLMTimeout(LLMError):
    """The server answered too slowly. Stop the run."""


class JSONLLM(Protocol):
    """Anything that can turn a prompt into a validated Pydantic object.

    Tests pass a fake that implements this; production uses LLMClient.
    """

    model_name: str

    def complete_json(
        self, system: str, user: str, model_cls: type[T], temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> T: ...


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

            client = OpenAI(
                api_key=self.config.api_key, base_url=self.config.base_url,
                timeout=self.config.timeout, max_retries=0,
            )
        self.client = client
        self.model_name = self.config.model or ""
        self.mode = "schema"
        self.last_seconds: float = 0.0

    def _downgrade(self) -> bool:
        i = MODES.index(self.mode)
        if i + 1 < len(MODES):
            self.mode = MODES[i + 1]
            return True
        return False

    def _messages(self, system: str, user: str, model_cls: type[BaseModel]) -> list[dict]:
        if self.mode != "schema":
            # Without server-side schema enforcement, the model needs to see the schema.
            schema = json.dumps(model_cls.model_json_schema(), ensure_ascii=False)
            system = system + "\n\nReply with only a JSON object matching this schema:\n" + schema
        else:
            system = system + "\n\nReply with only a JSON object."
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _create(self, messages: list[dict], model_cls: type[BaseModel], temperature: float, max_tokens: int):
        """One request. Returns (content, finish_reason). Downgrades the mode if refused."""
        from openai import APIConnectionError, APITimeoutError, BadRequestError, UnprocessableEntityError

        while True:
            kwargs: dict = {
                "model": self.model_name, "messages": messages,
                "temperature": temperature, "max_tokens": max_tokens,
            }
            if self.mode == "schema":
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": model_cls.__name__, "schema": model_cls.model_json_schema()},
                }
            elif self.mode == "json_object":
                kwargs["response_format"] = {"type": "json_object"}
            start = time.monotonic()
            try:
                resp = self.client.chat.completions.create(**kwargs)
            except APITimeoutError as e:
                raise LLMTimeout(
                    f"{self.model_name} took longer than {self.config.timeout:.0f}s ({self.mode} mode). "
                    "The model is too slow on this machine or is generating without stopping. "
                    "Try LLM_MAX_TOKENS=1024, a smaller model, or raise LLM_TIMEOUT in .env."
                ) from e
            except APIConnectionError as e:
                raise LLMUnreachable(
                    f"Can't reach {self.config.base_url}. Is Ollama (or your LLM server) running? ({e})"
                ) from e
            except (BadRequestError, UnprocessableEntityError):
                if self._downgrade():
                    messages = self._messages_from(messages, model_cls)
                    continue
                raise
            finally:
                self.last_seconds = time.monotonic() - start
            choice = resp.choices[0]
            return choice.message.content or "", getattr(choice, "finish_reason", None)

    def _messages_from(self, messages: list[dict], model_cls: type[BaseModel]) -> list[dict]:
        """Rebuild the first two messages for the current mode, keep any retry turns."""
        system = messages[0]["content"].split("\n\nReply with only a JSON object")[0]
        rebuilt = self._messages(system, messages[1]["content"], model_cls)
        return rebuilt + messages[2:]

    def complete_json(
        self, system: str, user: str, model_cls: type[T], temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> T:
        temp = self.config.temperature if temperature is None else temperature
        cap = min(max_tokens or self.config.max_tokens, self.config.max_tokens)
        messages = self._messages(system, user, model_cls)
        last_error = ""
        validation_retries = 0
        while True:
            raw, finish = self._create(messages, model_cls, temp, cap)
            if finish == "length":
                # Ran out of output budget before finishing: usually endless
                # whitespace in constrained mode. Try a looser mode.
                last_error = f"output hit the {cap}-token cap in {self.mode} mode"
                if self._downgrade():
                    messages = self._messages(system, user, model_cls)
                    continue
                raise LLMError(f"{self.model_name}: {last_error} in every mode.")
            try:
                return model_cls.model_validate_json(extract_json(raw))
            except ValidationError as e:
                last_error = str(e)
                if validation_retries >= 1:
                    break
                validation_retries += 1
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

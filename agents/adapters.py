import json
import os
import time
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    provider: Literal["ollama", "openai", "llamacpp"]
    model: str
    base_url: str
    base_url_env: str | None = None
    api_key_env: str | None = None
    weights_sha256: str | None = None
    runtime: str | None = None


@dataclass(frozen=True)
class Settings:
    temperature: float
    max_output_tokens: int
    context_tokens: int
    seed: int


@dataclass(frozen=True)
class Call:
    name: str
    arguments: object
    id: str | None = None


@dataclass(frozen=True)
class Turn:
    message: dict
    calls: list[Call]
    input_tokens: int | None
    output_tokens: int | None
    finish_reason: str | None
    model: str


class ProviderError(Exception):
    pass


def decode_arguments(value):
    if not isinstance(value, str):
        return value
    try:
        decoded = json.loads(value)
        json.dumps(decoded, allow_nan=False)
        return decoded
    except ValueError:
        return value


class Adapter:
    def __init__(self, spec, timeout, retries, transport=None):
        self.spec, self.retries = spec, retries
        base_url = os.getenv(spec.base_url_env, spec.base_url) if spec.base_url_env else spec.base_url
        headers = {}
        if spec.api_key_env:
            key = os.getenv(spec.api_key_env)
            if not key:
                raise ProviderError(f"Set {spec.api_key_env} to use {spec.label}.")
            headers["Authorization"] = f"Bearer {key}"
        self.http = httpx.Client(base_url=base_url.rstrip("/") + "/", timeout=timeout,
                                 headers=headers, transport=transport)

    def close(self):
        self.http.close()

    def request(self, method, path, payload=None):
        for retry in range(self.retries + 1):
            try:
                response = self.http.request(method, path, json=payload)
            except httpx.TransportError as exc:
                if retry == self.retries:
                    raise ProviderError(f"{self.spec.label} connection failed ({type(exc).__name__}).") from exc
            else:
                if response.is_success:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise ProviderError(f"{self.spec.label} returned invalid JSON.") from exc
                if response.status_code not in {408, 429, 500, 502, 503, 504} or retry == self.retries:
                    raise ProviderError(f"{self.spec.label} returned HTTP {response.status_code}.")
            time.sleep(min(2 ** retry, 8))
        raise AssertionError("Request loop ended without a result")

    def describe(self):
        return self.spec.model_dump()


class OllamaAdapter(Adapter):
    def describe(self):
        try:
            version = self.request("GET", "api/version")["version"]
            models = self.request("GET", "api/tags")["models"]
            found = next((model for model in models if model["name"] == self.spec.model), None)
            if found is None:
                raise ProviderError(f"Run ollama pull {self.spec.model} on the configured server.")
            return {**super().describe(), "server_version": version, "digest": found["digest"],
                    "details": found.get("details", {})}
        except (KeyError, TypeError) as exc:
            raise ProviderError("Ollama returned invalid model metadata.") from exc

    def complete(self, messages, tools, settings):
        body = {
            "model": self.spec.model, "messages": messages, "tools": tools,
            "stream": False, "think": False,
            "options": {
                "temperature": settings.temperature, "seed": settings.seed,
                "num_predict": settings.max_output_tokens, "num_ctx": settings.context_tokens,
            },
        }
        data = self.request("POST", "api/chat", body)
        try:
            raw = data["message"]
            native_calls = raw.get("tool_calls") or []
            calls = [Call(call["function"]["name"], decode_arguments(call["function"]["arguments"]))
                     for call in native_calls]
            message = {"role": "assistant", "content": raw.get("content") or ""}
            if native_calls:
                message["tool_calls"] = native_calls
            return Turn(message, calls, data.get("prompt_eval_count"), data.get("eval_count"),
                        data.get("done_reason"), data.get("model", self.spec.model))
        except (KeyError, TypeError, AttributeError) as exc:
            raise ProviderError("Ollama returned an invalid chat turn.") from exc

    def tool_message(self, call, content):
        return {"role": "tool", "tool_name": call.name, "content": content}


class OpenAIAdapter(Adapter):
    def options(self, settings):
        # GPT-5 reasoning models use the API's own sampling/seed settings.
        options = {"max_completion_tokens": settings.max_output_tokens}
        if not self.spec.model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
            options["temperature"] = settings.temperature
        return options

    def complete(self, messages, tools, settings):
        data = self.request("POST", "chat/completions", {
            "model": self.spec.model, "messages": messages, "tools": tools, **self.options(settings),
        })
        try:
            choice = data["choices"][0]
            raw = choice["message"]
            native_calls = raw.get("tool_calls") or []
            calls = [Call(call["function"]["name"], decode_arguments(call["function"]["arguments"]), call["id"])
                     for call in native_calls]
            message = {"role": "assistant", "content": raw.get("content")}
            if native_calls:
                message["tool_calls"] = native_calls
            usage = data.get("usage") or {}
            return Turn(message, calls, usage.get("prompt_tokens"), usage.get("completion_tokens"),
                        choice.get("finish_reason"), data.get("model", self.spec.model))
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise ProviderError(f"{self.spec.label} returned an invalid chat turn.") from exc

    def tool_message(self, call, content):
        return {"role": "tool", "tool_call_id": call.id, "content": content}


class LlamaCppAdapter(OpenAIAdapter):
    def describe(self):
        try:
            models = self.request("GET", "models")["data"]
            found = next((model for model in models if model["id"] == self.spec.model), None)
        except (KeyError, TypeError) as exc:
            raise ProviderError("llama.cpp returned invalid model metadata.") from exc
        if found is None:
            raise ProviderError(f"Start the llama.cpp server with --alias {self.spec.model}.")
        return {**super().describe(), "details": found.get("meta", {})}

    def options(self, settings):
        return {
            "max_tokens": settings.max_output_tokens, "temperature": settings.temperature,
            "seed": settings.seed, "chat_template_kwargs": {"enable_thinking": False},
        }


ADAPTERS = {"ollama": OllamaAdapter, "openai": OpenAIAdapter, "llamacpp": LlamaCppAdapter}

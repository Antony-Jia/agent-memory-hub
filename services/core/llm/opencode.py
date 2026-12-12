from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

DEFAULT_OPENCODE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_MODEL = "deepseek-v4.1-flash"
USER_AGENT = "agent-memory-hub/0.5"


class OpenCodeError(RuntimeError):
    pass


def load_project_env() -> None:
    """Load the repository-local .env without overriding real environment variables."""
    project_root = Path(__file__).resolve().parents[3]
    load_dotenv(project_root / ".env", override=False)


def _env_value(name: str) -> str | None:
    for candidate in (name, name.upper()):
        value = os.environ.get(candidate)
        if value and value.strip():
            return value.strip()
    return None


@dataclass(frozen=True)
class OpenCodeConfig:
    api_key: str
    base_url: str = DEFAULT_OPENCODE_URL
    model: str = DEFAULT_OPENCODE_MODEL
    timeout_seconds: float = 45.0

    @classmethod
    def from_env(cls) -> "OpenCodeConfig | None":
        load_project_env()
        api_key = _env_value("opencode_api_key")
        if not api_key:
            return None
        timeout_raw = _env_value("opencode_timeout_seconds")
        try:
            timeout = float(timeout_raw) if timeout_raw else 45.0
        except ValueError:
            timeout = 45.0
        return cls(
            api_key=api_key,
            base_url=(_env_value("opencode_url") or DEFAULT_OPENCODE_URL).rstrip("/"),
            model=_env_value("opencode_model") or DEFAULT_OPENCODE_MODEL,
            timeout_seconds=timeout,
        )

    @property
    def chat_completions_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    @property
    def models_url(self) -> str:
        base = self.base_url
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        return f"{base}/models"


class OpenCodeClient:
    """Small OpenAI-compatible client for OpenCode Go.

    OpenCode Go requires a stable x-opencode-session header for chat traffic and
    asks clients to identify themselves with a product-specific user agent.
    """

    def __init__(self, config: OpenCodeConfig, client: httpx.Client | None = None):
        self.config = config
        self._client = client

    @classmethod
    def from_env(cls) -> "OpenCodeClient | None":
        config = OpenCodeConfig.from_env()
        return cls(config) if config else None

    def validate(self) -> list[str]:
        response = self._request("GET", self.config.models_url, session_id=None)
        data = self._response_json(response)
        return [str(item.get("id")) for item in data.get("data", []) if item.get("id")]

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        session_id: str,
        temperature: float = 0.1,
        max_tokens: int = 2400,
    ) -> dict[str, Any]:
        payload = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        response = self._request("POST", self.config.chat_completions_url, payload=payload, session_id=session_id)
        data = self._response_json(response)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise OpenCodeError("OpenCode response did not contain a chat completion message") from exc
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise OpenCodeError("OpenCode returned an empty completion")
        return self._parse_json_content(content)

    def _request(
        self,
        method: str,
        url: str,
        *,
        payload: dict[str, Any] | None = None,
        session_id: str | None,
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        if session_id:
            headers["x-opencode-session"] = session_id
        if self._client is not None:
            return self._send(self._client, method, url, payload, headers)
        with httpx.Client(timeout=self.config.timeout_seconds) as client:
            return self._send(client, method, url, payload, headers)

    def _send(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        payload: dict[str, Any] | None,
        headers: dict[str, str],
    ) -> httpx.Response:
        try:
            response = client.request(method, url, json=payload, headers=headers, timeout=self.config.timeout_seconds)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:500]
            raise OpenCodeError(f"OpenCode request failed with HTTP {exc.response.status_code}: {detail}") from exc
        except httpx.HTTPError as exc:
            raise OpenCodeError(f"OpenCode request failed: {exc}") from exc

    @staticmethod
    def _response_json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise OpenCodeError("OpenCode returned a non-JSON HTTP response") from exc
        if not isinstance(data, dict):
            raise OpenCodeError("OpenCode HTTP response was not a JSON object")
        return data

    @staticmethod
    def _parse_json_content(content: str) -> dict[str, Any]:
        text = content.strip()
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start < 0 or end <= start:
                raise OpenCodeError("OpenCode did not return valid JSON") from None
            try:
                value = json.loads(text[start : end + 1])
            except json.JSONDecodeError as exc:
                raise OpenCodeError("OpenCode did not return valid JSON") from exc
        if not isinstance(value, dict):
            raise OpenCodeError("OpenCode JSON response was not an object")
        return value

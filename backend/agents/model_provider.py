from __future__ import annotations

import json
from typing import Any

import httpx


class ResponsesModelProvider:
    """OpenAI-compatible chat provider used by SiliconFlow and other vendors."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 120,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)

    def generate(
        self,
        instructions: str,
        input_text: str,
        *,
        max_tokens: int = 1800,
        temperature: float = 0.2,
    ) -> str:
        payload = self._chat(
            instructions,
            input_text,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        output_text = self._extract_chat_text(payload)
        if not output_text:
            raise ModelResponseError("模型响应中没有文本输出")
        return output_text.strip()

    def generate_json(
        self,
        instructions: str,
        input_text: str,
        *,
        max_tokens: int = 700,
    ) -> dict[str, Any]:
        payload = self._chat(
            instructions,
            input_text,
            max_tokens=max_tokens,
            temperature=0.1,
            response_format={"type": "json_object"},
        )
        text = self._extract_chat_text(payload).strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:].strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelResponseError("模型未返回有效 JSON") from exc
        if not isinstance(parsed, dict):
            raise ModelResponseError("模型 JSON 顶层必须是对象")
        return parsed

    def _chat(
        self,
        instructions: str,
        input_text: str,
        *,
        max_tokens: int,
        temperature: float,
        response_format: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not self.configured:
            raise ModelNotConfiguredError("模型密钥或模型名称未配置")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": input_text},
            ],
            "stream": False,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if response_format:
            body["response_format"] = response_format
        try:
            response = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = exc.response.text[:300]
            raise ModelResponseError(
                f"模型服务返回 HTTP {status}: {detail}"
            ) from exc
        except httpx.HTTPError as exc:
            raise ModelResponseError(
                f"模型服务连接失败：{type(exc).__name__}"
            ) from exc
        return response.json()

    @staticmethod
    def _extract_chat_text(payload: dict[str, Any]) -> str:
        choices = payload.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content")
        return content if isinstance(content, str) else ""


class ModelProviderError(RuntimeError):
    pass


class ModelNotConfiguredError(ModelProviderError):
    pass


class ModelResponseError(ModelProviderError):
    pass

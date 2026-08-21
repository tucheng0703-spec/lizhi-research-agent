from __future__ import annotations

import json
from time import monotonic, sleep
from threading import local
from typing import Any

import httpx


class ResponsesModelProvider:
    """OpenAI-compatible chat provider used by SiliconFlow and other vendors."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 60,
        max_retries: int = 1,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, min(max_retries, 1))
        self._local = local()
        self._client = httpx.Client(
            timeout=timeout_seconds,
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=30,
            ),
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)

    @property
    def last_usage(self) -> dict[str, int]:
        return getattr(
            self._local,
            "usage",
            {"prompt_tokens": 0, "completion_tokens": 0},
        )

    @property
    def last_request_trace(self) -> dict[str, Any]:
        return getattr(self._local, "request_trace", {})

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
        # DeepSeek V4 enables thinking by default. For bounded structured
        # research answers this increases latency and can consume the output
        # budget before the JSON body is complete. Keep it explicit and off;
        # a future deep-reasoning workflow can opt in separately.
        if "api.deepseek.com" in self.base_url.casefold():
            body["thinking"] = {"type": "disabled"}
        started = monotonic()
        self._local.request_trace = {
            "model_name": self.model,
            "duration_ms": 0,
            "thinking": "disabled" if "thinking" in body else "provider_default",
            "prompt_cache_hit_tokens": 0,
            "attempts": 0,
            "retried": False,
        }
        response: httpx.Response | None = None
        last_error: httpx.HTTPError | None = None
        for attempt in range(self.max_retries + 1):
            self._local.request_trace["attempts"] = attempt + 1
            self._local.request_trace["retried"] = attempt > 0
            try:
                response = self._client.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                break
            except httpx.HTTPStatusError as exc:
                last_error = exc
                retryable = exc.response.status_code in {
                    408, 409, 425, 429, 500, 502, 503, 504
                }
                if not retryable or attempt >= self.max_retries:
                    status = exc.response.status_code
                    detail = exc.response.text[:300]
                    self._raise_model_error(
                        started,
                        f"模型服务返回 HTTP {status}: {detail}",
                        exc,
                    )
            except (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadTimeout,
                httpx.WriteTimeout,
                httpx.PoolTimeout,
            ) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    self._raise_model_error(
                        started,
                        f"模型服务连接失败：{type(exc).__name__}",
                        exc,
                    )
            except httpx.HTTPError as exc:
                self._raise_model_error(
                    started,
                    f"模型服务连接失败：{type(exc).__name__}",
                    exc,
                )
            sleep(0.25 * (attempt + 1))
        if response is None:
            self._raise_model_error(
                started,
                "模型服务重试后仍不可用",
                last_error or httpx.HTTPError("unknown model error"),
            )
        payload = response.json()
        usage = payload.get("usage") or {}
        self._local.usage = {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
        }
        prompt_cache_hit_tokens = int(
            usage.get("prompt_cache_hit_tokens")
            or usage.get("cached_tokens")
            or 0
        )
        self._local.request_trace = {
            "model_name": self.model,
            "duration_ms": round((monotonic() - started) * 1000),
            "thinking": "disabled" if "thinking" in body else "provider_default",
            "prompt_cache_hit_tokens": prompt_cache_hit_tokens,
            "prompt_tokens": self._local.usage["prompt_tokens"],
            "completion_tokens": self._local.usage["completion_tokens"],
            "attempts": self._local.request_trace.get("attempts", 1),
            "retried": self._local.request_trace.get("retried", False),
        }
        return payload

    def _raise_model_error(
        self,
        started: float,
        message: str,
        cause: Exception,
    ) -> None:
        self._local.request_trace["duration_ms"] = round(
            (monotonic() - started) * 1000
        )
        error = ModelResponseError(message)
        raise error from cause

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

import httpx

from backend.agents.model_provider import ResponsesModelProvider


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": {
                "prompt_tokens": 20,
                "completion_tokens": 5,
                "prompt_cache_hit_tokens": 12,
            },
        }


class FakeClient:
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse()


def test_deepseek_structured_calls_disable_thinking_and_keep_trace():
    provider = ResponsesModelProvider(
        "test-key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
    )
    fake = FakeClient()
    provider._client = fake

    assert provider.generate_json("policy", "input") == {"ok": True}
    body = fake.calls[0][1]["json"]
    assert body["thinking"] == {"type": "disabled"}
    assert body["response_format"] == {"type": "json_object"}
    assert provider.last_request_trace["prompt_cache_hit_tokens"] == 12
    assert provider.last_request_trace["thinking"] == "disabled"


def test_transient_model_timeout_retries_exactly_once():
    provider = ResponsesModelProvider(
        "test-key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        max_retries=1,
    )

    class FlakyClient(FakeClient):
        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            if len(self.calls) == 1:
                raise httpx.ConnectTimeout("temporary timeout")
            return FakeResponse()

    fake = FlakyClient()
    provider._client = fake

    assert provider.generate_json("policy", "input") == {"ok": True}
    assert len(fake.calls) == 2
    assert provider.last_request_trace["attempts"] == 2
    assert provider.last_request_trace["retried"] is True

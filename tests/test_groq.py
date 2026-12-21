"""Groq client tests with mocked HTTP (no network, no real key)."""
import pytest
import requests

from text2sql.llm import groq as groq_mod
from text2sql.llm.base import LLMError, make_llm
from text2sql.llm.groq import GroqLLM, clean_text

FAKE_KEY = "gsk_" + "A1b2C3d4" * 6


class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def ok(content="SELECT 1", usage=None, headers=None):
    return FakeResp(200, {"choices": [{"message": {"content": content}}],
                          "usage": usage or {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}},
                    headers)


@pytest.fixture
def calls(monkeypatch):
    """Queue responses; record payloads and headers sent."""
    queue, sent = [], []

    def fake_post(url, json=None, timeout=None, headers=None):
        sent.append({"url": url, "json": json, "timeout": timeout, "headers": headers})
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    monkeypatch.setattr(groq_mod.requests, "post", fake_post)
    return queue, sent


def test_payload_and_cleaning(calls):
    queue, sent = calls
    queue.append(ok("【1】 SELECT\u00a0x \u2013 1 FROM t WHERE a = \u2018b\u2019\u200b",
                    headers={"x-ratelimit-remaining-requests": "97", "x-ratelimit-remaining-tokens": "7800",
                             "x-ratelimit-reset-tokens": "1m2.5s"}))
    llm = GroqLLM(api_key=FAKE_KEY, timeout_s=12, max_output_tokens=900)
    out = llm.complete("sys", "user")
    assert out == "[1] SELECT x - 1 FROM t WHERE a = 'b'"
    p = sent[0]["json"]
    assert p["model"] == "openai/gpt-oss-120b" and p["temperature"] == 0 and p["seed"] == 7
    assert p["reasoning_effort"] == "low" and p["include_reasoning"] is False
    assert p["max_completion_tokens"] == 900 and "response_format" not in p
    assert p["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "user"}]
    assert sent[0]["timeout"] == 12 and sent[0]["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    u = llm.last_usage
    assert u["total_tokens"] == 120 and u["remaining_requests"] == 97 and u["remaining_tokens"] == 7800
    assert u["reset_tokens_s"] == pytest.approx(62.5)


def test_json_mode_and_non_reasoning_model(calls):
    queue, sent = calls
    queue.append(ok('{"status": "answerable"}'))
    GroqLLM(model="some/other-model", api_key=FAKE_KEY).complete("s", "u", json_mode=True)
    p = sent[0]["json"]
    assert p["response_format"] == {"type": "json_object"}
    assert "reasoning_effort" not in p and "include_reasoning" not in p


def test_json_failure_retries_once_without_json_mode(calls):
    queue, sent = calls
    queue += [FakeResp(400, {"error": {"message": "Failed to generate JSON", "type": "invalid_request_error"}}),
              ok('{"status": "ambiguous"}')]
    assert GroqLLM(api_key=FAKE_KEY).complete("s", "u", json_mode=True) == '{"status": "ambiguous"}'
    assert "response_format" in sent[0]["json"] and "response_format" not in sent[1]["json"]


def test_fallback_only_when_model_is_gone(calls):
    queue, sent = calls
    queue += [FakeResp(404, {"error": {"message": "The model `openai/gpt-oss-120b` does not exist"}}), ok()]
    llm = GroqLLM(fallback_model="openai/gpt-oss-20b", api_key=FAKE_KEY)
    assert llm.complete("s", "u") == "SELECT 1"
    assert [c["json"]["model"] for c in sent] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]


def test_short_rate_limit_is_waited_out_once(calls, monkeypatch):
    queue, sent = calls
    slept = []
    monkeypatch.setattr(groq_mod.time, "sleep", slept.append)
    queue += [FakeResp(429, {"error": {"message": "Rate limit reached"}}, {"retry-after": "3"}), ok()]
    assert GroqLLM(api_key=FAKE_KEY).complete("s", "u") == "SELECT 1"
    assert slept == [pytest.approx(3.2)] and len(sent) == 2
    queue += [FakeResp(429, None, {"retry-after": "2"}), FakeResp(429, None, {"retry-after": "2"})]
    with pytest.raises(LLMError, match="retry after 2 s"):
        GroqLLM(api_key=FAKE_KEY).complete("s", "u")


def test_rate_limit_does_not_use_fallback(calls):
    queue, sent = calls
    queue.append(FakeResp(429, {"error": {"message": "Rate limit reached for model"}}, {"retry-after": "17"}))
    with pytest.raises(LLMError, match="retry after 17 s"):
        GroqLLM(fallback_model="openai/gpt-oss-20b", api_key=FAKE_KEY).complete("s", "u")
    assert len(sent) == 1


@pytest.mark.parametrize("resp,fragment", [
    (FakeResp(401, {"error": {"message": f"Invalid API Key {FAKE_KEY}"}}), "rejected the API key"),
    (FakeResp(403, None), "rejected the API key"),
    (FakeResp(413, {"error": {"message": "Request too large"}}), "too large"),
    (FakeResp(503, None), "service error (HTTP 503)"),
    (FakeResp(422, {"error": {"message": f"bad thing with key {FAKE_KEY} and gsk_zzzz"}}), "HTTP 422"),
    (FakeResp(200, {"choices": [{"message": {"content": ""}}]}), "empty answer"),
    (FakeResp(200, {"unexpected": 1}), "Unexpected response"),
])
def test_errors_are_safe(calls, resp, fragment):
    queue, _ = calls
    queue.append(resp)
    with pytest.raises(LLMError) as e:
        GroqLLM(api_key=FAKE_KEY).complete("s", "u")
    assert fragment in str(e.value)
    assert FAKE_KEY not in str(e.value) and "gsk_" not in str(e.value)


@pytest.mark.parametrize("exc,fragment", [(requests.Timeout("slow"), "did not respond within 30 s"),
                                          (requests.ConnectionError("dns"), "could not be reached")])
def test_network_errors(calls, exc, fragment):
    queue, _ = calls
    queue.append(exc)
    with pytest.raises(LLMError, match=fragment):
        GroqLLM(api_key=FAKE_KEY).complete("s", "u")


def test_missing_key_never_calls_api(calls, monkeypatch):
    _, sent = calls
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(LLMError, match="GROQ_API_KEY is not configured"):
        GroqLLM().complete("s", "u")
    assert sent == []


def test_key_from_env_and_not_in_repr(calls, monkeypatch):
    queue, sent = calls
    monkeypatch.setenv("GROQ_API_KEY", FAKE_KEY)
    queue.append(ok())
    llm = GroqLLM()
    llm.complete("s", "u")
    assert sent[0]["headers"]["Authorization"].endswith(FAKE_KEY)
    assert FAKE_KEY not in repr(llm) and FAKE_KEY not in str(vars(llm))


def test_make_llm_groq(monkeypatch):
    from text2sql.config import get_settings
    llm = make_llm(get_settings(llm_provider="groq", groq_model="openai/gpt-oss-20b", groq_fallback_model=""))
    assert isinstance(llm, GroqLLM) and llm.name == "groq:openai/gpt-oss-20b"


def test_clean_text_keeps_ascii():
    s = "SELECT a, 'x' FROM t -- ok"
    assert clean_text(s) == s

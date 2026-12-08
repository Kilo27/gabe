import json
from types import SimpleNamespace as NS

import httpx

from gabe.providers.anthropic_provider import AnthropicProvider
from gabe.providers.base import ToolResult
from gabe.providers.openai_compatible import OpenAICompatibleProvider
from gabe.tools.registry import Tool, schema

TOOL = Tool("echo", "Echo text", schema({"text": {"type": "string"}}), lambda text: text)


class FakeStream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


def test_anthropic_request_shape_and_parsing():
    sent = {}
    msg = NS(
        content=[NS(type="thinking", thinking=""), NS(type="tool_use", id="t1", name="echo", input={"text": "hi"})],
        stop_reason="tool_use",
        usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0),
    )

    def stream(**kw):
        sent.update(kw)
        return FakeStream(msg)

    client = NS(beta=NS(messages=NS(stream=stream)))
    conv = AnthropicProvider(client=client).start("sys", [TOOL])
    conv.add_user("hello")
    r = conv.step()
    assert r.stop == "tool_use" and r.tool_calls[0].input == {"text": "hi"}
    assert sent["model"] == "claude-opus-5-5"
    assert sent["fallbacks"] == "default" and sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert sent["tools"][0]["eager_input_streaming"] is True
    assert "thinking" not in sent and "temperature" not in sent
    # assistant content (incl. thinking block) is stored unchanged
    assert conv.messages[-1]["content"] is msg.content
    conv.add_tool_results([ToolResult("t1", "hi"), ToolResult("t2", "bad", True)])
    blocks = conv.messages[-1]["content"]
    assert len(blocks) == 2 and blocks[1]["is_error"] is True


def test_openai_compatible_tool_call_roundtrip():
    seen = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "echo", "arguments": "{\"text\": \"yo\"}"}}],
            }}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "yo"}}]})

    p = OpenAICompatibleProvider(base_url="http://local/v1", model="glm-5.3", transport=httpx.MockTransport(handler))
    conv = p.start("sys", [TOOL])
    conv.add_user("say yo")
    r = conv.step()
    assert r.stop == "tool_use" and r.tool_calls[0].input == {"text": "yo"}
    conv.add_tool_results([ToolResult("c1", "yo")])
    r2 = conv.step()
    assert r2.stop == "done" and r2.text == "yo"
    assert seen[0]["tools"][0]["function"]["name"] == "echo"
    assert seen[1]["messages"][-1] == {"role": "tool", "tool_call_id": "c1", "content": "yo"}


# -- several providers at once ---------------------------------------------------

from tests.conftest import ScriptedProvider  # noqa: E402
from gabe.providers import Router, key_vars, make_provider, own_model, split_ref, tier_models  # noqa: E402
from gabe.providers.base import StepResult  # noqa: E402


class _Backend(ScriptedProvider):
    """A provider that remembers which model each conversation was started on."""

    def __init__(self, name, made):
        super().__init__([])
        self.name, self.model, self.made = name, None, made

    def with_model(self, model):
        other = _Backend(self.name, self.made)
        other.model, other.script, other.log = model, self.script, self.log
        return other

    def start(self, system, tools):
        self.made.append((self.name, self.model))
        self.script.append(StepResult("hi", [], "done", usage={"model": self.model, "input_tokens": 1}))
        return super().start(system, tools)


MAIN = {"kind": "anthropic", "model": "claude-opus-5-5",
        "tiers": {"haiku": "zai:glm-5.3-flash", "sonnet": "openai:gpt-6-mini"}}
EXTRA = {"zai": {"kind": "openai_compatible", "base_url": "https://api.z.ai/api/paas/v4", "api_key": "${ZAI_API_KEY}"},
         "openai": {"kind": "openai_compatible", "base_url": "https://api.openai.com/v1", "api_key": "${OPENAI_API_KEY}"}}


def _router():
    made, backends = [], {}

    def make(spec):
        name = next(n for n, s in {"anthropic": {"kind": "anthropic"}, **EXTRA}.items()
                    if s.get("base_url") == spec.get("base_url"))
        backends[name] = _Backend(name, made)
        return backends[name]

    return make_provider(MAIN, EXTRA, make=make), made, backends


def test_tiers_run_on_models_from_different_providers():
    r, made, backends = _router()
    assert isinstance(r, Router) and backends == {}  # nothing connects until a model on it is used
    for tier in ("haiku", "sonnet", "opus", None):
        conv = r.for_tier(tier).start("sys", [])
        conv.add_user("x")
        step = conv.step()
    assert made == [("zai", "glm-5.3-flash"), ("openai", "gpt-6-mini"), ("anthropic", "claude-opus-5-5"),
                    ("anthropic", "claude-opus-5-5")]
    assert step.usage["provider"] == "anthropic"  # usage says who served it
    assert set(backends) == {"zai", "openai", "anthropic"}  # one connection each, shared by every model on it


def test_model_references():
    names = {"anthropic", "zai", "local"}
    assert split_ref("zai:glm-5.3", names, "anthropic") == ("zai", "glm-5.3")
    assert split_ref("claude-opus-5-5", names, "anthropic") == ("anthropic", "claude-opus-5-5")
    assert split_ref("llama3:8b", names, "local") == ("local", "llama3:8b")  # not a provider's name
    assert split_ref({"provider": "zai", "model": "glm-5.3"}, names, "anthropic") == ("zai", "glm-5.3")
    assert own_model({"kind": "openai_compatible", "model": "glm-5.3"}) == "local:glm-5.3"
    assert own_model({"kind": "anthropic", "model": "zai:glm-5.3"}, EXTRA) == "zai:glm-5.3"
    tiers = tier_models(MAIN, EXTRA)
    assert tiers == {"haiku": "zai:glm-5.3-flash", "sonnet": "openai:gpt-6-mini", "opus": "anthropic:claude-opus-5-5"}
    assert key_vars(MAIN, EXTRA) == ["ZAI_API_KEY", "OPENAI_API_KEY"]


def test_gabe_itself_can_run_on_another_provider():
    r, made, _ = _router()
    r.with_model("zai:glm-5.3").start("s", [])
    r.with_model("claude-sonnet-5-5").start("s", [])
    assert made == [("zai", "glm-5.3"), ("anthropic", "claude-sonnet-5-5")]


def test_a_provider_can_not_share_the_main_ones_name():
    import pytest

    with pytest.raises(ValueError):
        make_provider(MAIN, {"anthropic": {"kind": "anthropic"}})
    with pytest.raises(ValueError):
        make_provider(MAIN, {"x": {"kind": "gemini"}})
    with pytest.raises(ValueError, match="no provider named"):
        make_provider(MAIN, {}).backend("nope")


def test_openai_compatible_key_from_env_and_max_completion_tokens(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    seen = []

    def handler(request: httpx.Request):
        seen.append((request.headers["authorization"], json.loads(request.content) if request.content else None,
                     request.url.path))
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-6"}, {"id": "gpt-6-mini"}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})

    p = OpenAICompatibleProvider(base_url="https://api.openai.com/v1", model="gpt-6", api_key="${OPENAI_API_KEY}",
                                 max_tokens_param="max_completion_tokens", transport=httpx.MockTransport(handler))
    assert p.list_models() == ["gpt-6", "gpt-6-mini"]
    conv = p.start("s", [])
    conv.add_user("hi")
    conv.step()
    auth, body, _ = seen[-1]
    assert auth == "Bearer sk-test" and body["max_completion_tokens"] == 8192 and "max_tokens" not in body


def test_cost_uses_the_providers_own_price_first():
    from gabe.usage import cost

    pricing = {"glm-5.3": {"input": 1.0, "output": 1.0}, "openrouter:glm-5.3": {"input": 2.0, "output": 2.0}}
    e = {"model": "glm-5.3", "input_tokens": 1_000_000, "output_tokens": 0}
    assert cost(e, pricing) == 1.0
    assert cost({**e, "provider": "openrouter"}, pricing) == 2.0
    assert cost({**e, "provider": "zai"}, pricing) == 1.0

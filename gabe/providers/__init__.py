"""Model providers. Gabe talks to models only through the Provider interface,
so the Anthropic API can be swapped for a locally hosted model (e.g. GLM served
by vLLM/SGLang) by changing config, not code.

Several providers can be set up at once (`provider:` is the main one, `providers:` adds
others by name). Gabe's own model and each tier (haiku / sonnet / opus) can then point at
a model on any of them with a model reference: "<provider>:<model>", e.g. "zai:glm-5.3",
or a bare model id for the main provider. So routine work can go to the cheapest model
that does it well and hard work to the best one, whoever serves it.
"""

from __future__ import annotations

import copy
import threading
from typing import Any, Callable

from gabe.providers.base import Conversation, Provider, StepResult, ToolCall, ToolResult

KINDS = ("anthropic", "openai_compatible")


def main_name(cfg: dict[str, Any] | None) -> str:
    """The main provider's name in model references: `name:`, else one from its kind."""
    cfg = cfg or {}
    if cfg.get("name"):
        return str(cfg["name"])
    return "anthropic" if cfg.get("kind", "anthropic") == "anthropic" else "local"


def all_specs(cfg: dict[str, Any] | None, extra: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Every provider by name, the main one first."""
    cfg = cfg or {"kind": "anthropic"}
    specs = {main_name(cfg): {k: v for k, v in cfg.items() if k not in ("name", "tiers")}}
    for name, spec in (extra or {}).items():
        if str(name) in specs:
            raise ValueError(f"provider '{name}' is set up twice (it's also the main provider's name)")
        specs[str(name)] = dict(spec or {})
    return specs


def split_ref(ref: Any, names: Any, main: str) -> tuple[str, str]:
    """A model reference → (provider name, model id). A prefix that isn't a provider's name is
    part of the model id (e.g. Ollama's "llama3:8b"), on the main provider."""
    if isinstance(ref, dict):
        return str(ref.get("provider") or main), str(ref.get("model") or "")
    text = str(ref)
    head, sep, rest = text.partition(":")
    if sep and head in names and rest:
        return head, rest
    return main, text


def _default_model(spec: dict[str, Any]) -> str:
    if spec.get("model"):
        return str(spec["model"])
    if spec.get("kind", "anthropic") == "anthropic":
        from gabe.providers.anthropic_provider import DEFAULT_MODEL

        return DEFAULT_MODEL
    return "glm"


def own_model(cfg: dict[str, Any], extra: dict[str, Any] | None = None) -> str:
    """The model Gabe itself runs on, as "<provider>:<model>"."""
    specs = all_specs(cfg, extra)
    main = main_name(cfg)
    name, model = split_ref(_default_model(cfg or {}), specs, main)
    return f"{name}:{model}"


def tier_models(cfg: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, str]:
    """"<provider>:<model>" for each tier (haiku / sonnet / opus). A tier with no entry uses
    the main provider's defaults (Claude's tiers on Anthropic); none at all: Gabe's own model."""
    cfg = cfg or {"kind": "anthropic"}
    specs = all_specs(cfg, extra)
    main = main_name(cfg)
    tiers: dict[str, Any] = {}
    if cfg.get("kind", "anthropic") == "anthropic":
        from gabe.providers.anthropic_provider import DEFAULT_TIERS

        tiers = dict(DEFAULT_TIERS)
    tiers.update(cfg.get("tiers") or {})
    out = {}
    for tier, ref in tiers.items():
        name, model = split_ref(ref, specs, main)
        out[tier] = f"{name}:{model}"
    return out


def _make_one(spec: dict[str, Any]) -> Provider:
    kind = spec.get("kind", "anthropic")
    opts = {k: v for k, v in spec.items() if k not in ("kind", "tiers", "name", "label")}
    if kind == "anthropic":
        from gabe.providers.anthropic_provider import AnthropicProvider

        return AnthropicProvider(**opts)
    if kind == "openai_compatible":
        from gabe.providers.openai_compatible import OpenAICompatibleProvider

        return OpenAICompatibleProvider(**opts)
    raise ValueError(f"unknown provider kind '{kind}' (use {' or '.join(KINDS)})")


class Router(Provider):
    """Every configured provider behind one Provider. `with_model` / `for_tier` pick a model on
    any of them; each provider's connection is made the first time a model on it is used (so an
    unused provider with no key set never gets in the way) and shared after that."""

    def __init__(self, specs: dict[str, dict[str, Any]], main: str, target: tuple[str, str],
                 tiers: dict[str, str], make: Callable[[dict[str, Any]], Provider] = _make_one) -> None:
        self.specs = specs
        self.main = main
        self.target = target
        self.tiers = tiers
        self._make = make
        self._backends: dict[str, Provider] = {}
        self._lock = threading.Lock()

    @property
    def model(self) -> str:
        return f"{self.target[0]}:{self.target[1]}"

    def backend(self, name: str) -> Provider:
        with self._lock:
            if name not in self._backends:
                if name not in self.specs:
                    raise ValueError(f"no provider named '{name}' is set up (have: {', '.join(self.specs)})")
                self._backends[name] = self._make(self.specs[name])
            return self._backends[name]

    def resolve(self, ref: Any) -> tuple[str, str]:
        return split_ref(ref, self.specs, self.main)

    def with_model(self, model: str) -> "Router":
        target = self.resolve(model)
        if target == self.target:
            return self
        other = copy.copy(self)  # shares the backends (and their connections)
        other.target = target
        return other

    def start(self, system: str, tools: list) -> Conversation:
        name, model = self.target
        return _Tagged(self.backend(name).with_model(model).start(system, tools), name)


class _Tagged(Conversation):
    """Adds which provider answered to each step's usage, so usage and cost add up per provider."""

    def __init__(self, inner: Conversation, provider: str) -> None:
        self.inner = inner
        self.provider = provider

    def add_user(self, text: str) -> None:
        self.inner.add_user(text)

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self.inner.add_tool_results(results)

    def step(self) -> StepResult:
        result = self.inner.step()
        if result.usage:
            result.usage = {**result.usage, "provider": self.provider}
        return result

    def __getattr__(self, name: str) -> Any:  # e.g. .messages, for tests and debugging
        return getattr(self.inner, name)


def key_env(name: str) -> str:
    """The environment variable (and keychain entry) a provider's key is kept in."""
    import re

    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper() + "_API_KEY"


def key_vars(cfg: dict[str, Any] | None, extra: dict[str, Any] | None = None) -> list[str]:
    """Every ${VAR} the providers' settings use, so the desktop app can load them from the keychain."""
    import re

    out: list[str] = []
    for spec in all_specs(cfg, extra).values():
        for value in spec.values():
            if isinstance(value, str):
                out += [v for v in re.findall(r"\$\{(\w+)\}", value) if v not in out]
    return out


def own_key_env(cfg: dict[str, Any] | None, extra: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]] | None:
    """Where the key for Gabe's own model goes: (environment variable, provider settings). None
    when that provider takes no key (a local server)."""
    import re

    specs = all_specs(cfg, extra)
    spec = specs.get(own_model(cfg or {}, extra).split(":", 1)[0]) or {}
    m = re.fullmatch(r"\$\{(\w+)\}", str(spec.get("api_key") or ""))
    if m:
        return m.group(1), spec
    if spec.get("kind", "anthropic") == "anthropic" and not spec.get("api_key"):
        return "ANTHROPIC_API_KEY", spec
    return None


def model_ready(cfg: dict[str, Any] | None, extra: dict[str, Any] | None = None) -> bool:
    """Whether Gabe's own model can be reached: its provider has a key, or takes none."""
    specs = all_specs(cfg, extra)
    return has_key(specs.get(own_model(cfg or {}, extra).split(":", 1)[0]) or {}) is not False


def has_key(spec: dict[str, Any]) -> bool | None:
    """Whether a provider's key is there. None: it doesn't take one (a local server)."""
    import os

    from gabe.providers.base import expand

    if spec.get("api_key"):
        return bool(expand(spec["api_key"]))
    if spec.get("kind", "anthropic") == "anthropic":
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return None


def make_provider(cfg: dict[str, Any] | None, providers: dict[str, Any] | None = None,
                  make: Callable[[dict[str, Any]], Provider] = _make_one) -> Router:
    """`cfg`: the main provider (`provider:` in gabe.yaml). `providers`: any others, by name."""
    cfg = cfg or {"kind": "anthropic"}
    specs = all_specs(cfg, providers)
    for name, spec in specs.items():
        if spec.get("kind", "anthropic") not in KINDS:
            raise ValueError(f"provider '{name}': unknown kind '{spec.get('kind')}' (use {' or '.join(KINDS)})")
    main = main_name(cfg)
    target = split_ref(_default_model(cfg), specs, main)
    # A backend is always told which model to run (start → with_model), so its own `model:`
    # is only a default. Drop it on the main one: it may name another provider's model.
    specs[main].pop("model", None)
    return Router(specs, main, target, tier_models(cfg, providers), make)


__all__ = ["own_model", "tier_models", "split_ref", "main_name", "all_specs", "Router", "Conversation",
           "Provider", "StepResult", "ToolCall", "ToolResult", "make_provider", "KINDS", "key_env", "key_vars",
           "has_key"]

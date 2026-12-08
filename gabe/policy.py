"""Approval policy: decides whether a tool call runs, needs a human, or is blocked.

Every company sets its own rules in config. Defaults are by risk level; per-tool
and per-integration overrides win over the defaults.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from gabe.tools.registry import Risk, Tool


class Decision(str, enum.Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


_STRICTNESS = {Decision.ALLOW: 0, Decision.ASK: 1, Decision.DENY: 2}


def stricter(a: Decision, b: Decision) -> Decision:
    return a if _STRICTNESS[a] >= _STRICTNESS[b] else b


@dataclass
class Declined:
    """A refusal that carries a note back to the model. Falsy, like False."""

    note: str = ""

    def __bool__(self) -> bool:
        return False


# Called when a decision is ASK: return True to approve the call, or False / Declined(note)
# to refuse it. An approver may edit `args` in place before approving (edit-then-approve).
Approver = Callable[[Tool, dict[str, Any]], "bool | Declined"]


def deny_all(tool: Tool, args: dict[str, Any]) -> bool:
    """Approver for unattended runs: anything that needs a human is refused."""
    return False


@dataclass
class Policy:
    defaults: dict[Risk, Decision] = field(
        default_factory=lambda: {
            Risk.READ: Decision.ALLOW,
            Risk.WRITE: Decision.ALLOW,
            Risk.EXTERNAL: Decision.ASK,
        }
    )
    tool_overrides: dict[str, Decision] = field(default_factory=dict)
    integration_overrides: dict[str, Decision] = field(default_factory=dict)
    # Per-agent limit on top of the company rules (a team member's freedom level).
    # It can only make a decision stricter, never looser.
    ceiling: dict[Risk, Decision] = field(default_factory=dict)
    # The same, for single actions (an agent's own "ask me before" rows).
    tool_ceiling: dict[str, Decision] = field(default_factory=dict)

    def decide(self, tool: Tool) -> Decision:
        if tool.name in self.tool_overrides:
            decision = self.tool_overrides[tool.name]
        else:
            if tool.integration in self.integration_overrides:
                decision = self.integration_overrides[tool.integration]
            else:
                decision = self.defaults.get(tool.risk, Decision.ASK)
            if tool.ask_first:
                decision = stricter(decision, Decision.ASK)
        decision = stricter(decision, self.ceiling.get(tool.risk, Decision.ALLOW))
        return stricter(decision, self.tool_ceiling.get(tool.name, Decision.ALLOW))

    def restricted(self, ceiling: dict[Risk, Decision], tools: dict[str, Decision] | None = None) -> "Policy":
        """A copy of this policy that is at least as strict as `ceiling` and the per-action
        `tools` limits (and the current one)."""
        merged = {r: stricter(self.ceiling.get(r, Decision.ALLOW), ceiling.get(r, Decision.ALLOW)) for r in Risk}
        per_tool = dict(self.tool_ceiling)
        for name, d in (tools or {}).items():
            per_tool[name] = stricter(per_tool.get(name, Decision.ALLOW), Decision(d))
        return replace(self, ceiling=merged, tool_ceiling=per_tool)

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> "Policy":
        cfg = cfg or {}
        policy = cls()
        for risk, decision in (cfg.get("defaults") or {}).items():
            policy.defaults[Risk(risk)] = Decision(decision)
        policy.tool_overrides = {k: Decision(v) for k, v in (cfg.get("tools") or {}).items()}
        policy.integration_overrides = {
            k: Decision(v) for k, v in (cfg.get("integrations") or {}).items()
        }
        return policy


# ---------------------------------------------------------------------------
# Standing approvals ("Stop asking for these"): after a person says yes to the same agent
# doing the same action for the same people several times without changing anything, the
# app offers to stop asking. Each one is kept in config under policy.exceptions as
# {id, agent, tool, people} and only ever turns an "ask" into a yes; "never" still wins.

PEOPLE_KEYS = ("to", "cc", "bcc", "attendees", "channel")
OFFER_AFTER = 3


def people(args: dict[str, Any] | None) -> list[str]:
    """Who an action reaches: recipients, attendees or a Slack channel, lower-cased."""
    out: set[str] = set()
    for key in PEOPLE_KEYS:
        v = (args or {}).get(key)
        for x in [v] if isinstance(v, str) else v if isinstance(v, list) else []:
            if isinstance(x, dict):
                x = x.get("email") or x.get("name") or ""
            x = str(x).strip().lower()
            if x:
                out.add(x)
    return sorted(out)


def standing_match(exceptions: list[dict[str, Any]], agent: str, tool: str,
                   args: dict[str, Any]) -> dict[str, Any] | None:
    """The standing approval covering this call, if any. Only calls that reach named people
    can be covered, and only if every one of them is on the list."""
    who = set(people(args))
    if not who:
        return None
    for e in exceptions or []:
        if e.get("agent") == agent and e.get("tool") == tool and who <= set(e.get("people") or []):
            return e
    return None


def standing_offer(history: list[dict[str, Any]], exceptions: list[dict[str, Any]],
                   rec: dict[str, Any]) -> dict[str, Any] | None:
    """After a yes: offer to stop asking if the last OFFER_AFTER decisions for this agent,
    action and people were all unchanged yeses."""
    if rec.get("kind", "approval") != "approval" or rec.get("status") != "approved" or rec.get("edited"):
        return None
    who = people(rec.get("args"))
    if not who or standing_match(exceptions, rec["agent"], rec["tool"], rec["args"]):
        return None
    same = [a for a in history
            if a.get("kind", "approval") == "approval" and a.get("agent") == rec["agent"]
            and a.get("tool") == rec["tool"] and a.get("status") in ("approved", "rejected")
            and people(a.get("original_args") or a.get("args")) == who]
    recent = sorted(same, key=lambda a: a.get("decided") or "")[-OFFER_AFTER:]
    if len(recent) == OFFER_AFTER and all(a["status"] == "approved" and not a.get("edited") for a in recent):
        return {"agent": rec["agent"], "tool": rec["tool"], "people": who}
    return None

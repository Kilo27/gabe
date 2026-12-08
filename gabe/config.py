"""Company configuration. Everything that differs between companies lives here
(or in playbooks/integrations it points to), never in Gabe's code."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


# What Gabe keeps for itself when it has a team: enough to brief them well.
DEFAULT_OWN_TOOLS = ("get_current_time", "recall")


@dataclass
class IntegrationSpec:
    name: str  # built-in name ("tasks") or dotted module path ("acme_gabe.crm")
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass
class DelegateSpec:
    name: str
    description: str
    instructions: str
    tools: list[str] | None = None  # None = every tool Gabe has (except delegation)


@dataclass
class Config:
    root: Path
    path: Path | None = None  # the YAML file this came from
    assistant_name: str = "Gabe"
    paused: bool = False  # Gabe itself is paused by a person
    # Tools Gabe uses directly when it has a team; the rest is done by team members.
    own_tools: list[str] = field(default_factory=lambda: list(DEFAULT_OWN_TOOLS))
    company: dict[str, Any] = field(default_factory=dict)
    provider: dict[str, Any] = field(default_factory=lambda: {"kind": "anthropic"})
    # Other providers by name; Gabe's model and each tier can be "<name>:<model>" on any of them.
    providers: dict[str, dict[str, Any]] = field(default_factory=dict)
    data_dir: Path = Path("data")
    playbooks_dir: Path | None = None
    integrations: list[IntegrationSpec] = field(default_factory=list)
    policy: dict[str, Any] = field(default_factory=dict)
    delegates: list[DelegateSpec] = field(default_factory=list)
    briefing: dict[str, Any] = field(default_factory=dict)
    team_file: Path | None = None  # the hierarchy, edited on the app's Agents screen; see gabe/team.py

    def team(self):
        """The current team. Read fresh each time so edits from the Agents screen take effect."""
        from gabe.team import Member, Team, load_team

        if self.team_file is not None:
            return load_team(self.team_file)
        # Older configs: `delegates:` all report straight to Gabe.
        return Team([
            Member(id=d.name, name=d.name.replace("_", " ").capitalize(), job=d.description,
                   instructions=d.instructions, skills=d.tools)
            for d in self.delegates
        ])

    pricing: dict[str, dict[str, float]] = field(default_factory=dict)  # model -> $/M tokens

    def make_provider(self):
        """Every configured provider behind one Provider (gabe/providers)."""
        from gabe.providers import make_provider

        return make_provider(self.provider, self.providers)

    def playbooks(self) -> list[tuple[str, str]]:
        if not self.playbooks_dir or not self.playbooks_dir.is_dir():
            return []
        return [(p.stem, p.read_text().strip()) for p in sorted(self.playbooks_dir.glob("*.md"))]


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    path = Path(path or os.environ.get("GABE_CONFIG", "config/gabe.yaml"))
    raw = yaml.safe_load(path.read_text()) or {}
    root = path.resolve().parent

    def rel(p: str | None) -> Path | None:
        if p is None:
            return None
        q = Path(p)
        return q if q.is_absolute() else (root / q).resolve()

    integrations = []
    for item in raw.get("integrations") or []:
        if isinstance(item, str):
            integrations.append(IntegrationSpec(item))
        else:
            integrations.append(IntegrationSpec(item["name"], item.get("settings") or {}))

    delegates = [
        DelegateSpec(
            name=name,
            description=spec.get("description", ""),
            instructions=spec.get("instructions", ""),
            tools=spec.get("tools"),
        )
        for name, spec in (raw.get("delegates") or {}).items()
    ]

    if raw.get("team_file") and raw.get("delegates"):
        raise ValueError("Use either `team_file` or `delegates` in config, not both. Move delegates into the team file.")

    return Config(
        root=root,
        path=path.resolve(),
        assistant_name=(raw.get("assistant") or {}).get("name", "Gabe"),
        paused=bool((raw.get("assistant") or {}).get("paused", False)),
        own_tools=list((raw.get("assistant") or {}).get("own_tools", DEFAULT_OWN_TOOLS)),
        company=raw.get("company") or {},
        provider=raw.get("provider") or {"kind": "anthropic"},
        providers={str(k): dict(v or {}) for k, v in (raw.get("providers") or {}).items()},
        data_dir=rel(raw.get("data_dir", "../data")),
        playbooks_dir=rel(raw.get("playbooks_dir")),
        integrations=integrations,
        policy=raw.get("policy") or {},
        delegates=delegates,
        briefing=raw.get("briefing") or {},
        team_file=rel(raw.get("team_file")),
        pricing=raw.get("pricing") or {},
    )

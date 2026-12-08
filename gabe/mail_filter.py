"""What the mailbox tools show Gabe: mail the person has said they don't want.

Rules live in data/email/filter.json and are changed by asking Gabe in chat (the
`email_filter` tool), so nothing company-specific goes in the code or the config.
Filtering happens inside search_email, so the daily brief, chat and approvals
never see the mail that was filtered out.

Rules:
- block_marketing: hide Gmail's Promotions and Social tabs, and anything with a
  List-Unsubscribe header (newsletters, bulk mail).
- block_domains: hide mail from these domains and their subdomains (linkedin.com).
- block_senders: hide mail from these exact addresses.
- block_subject_words: hide mail whose subject contains one of these words.
- allow_senders: always show these addresses, even if the rules above match.
"""

from __future__ import annotations

import json
from email.utils import parseaddr
from pathlib import Path
from typing import Any

DEFAULT_RULES: dict[str, Any] = {
    "block_marketing": True,
    "block_domains": [],
    "block_senders": [],
    "block_subject_words": [],
    "allow_senders": [],
}

_MARKETING_LABELS = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"}
_LIST_KEYS = ("block_domains", "block_senders", "block_subject_words", "allow_senders")


def rules_path(data_dir: Path) -> Path:
    return data_dir / "email" / "filter.json"


def load_rules(data_dir: Path) -> dict[str, Any]:
    path = rules_path(data_dir)
    rules = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_RULES.items()}
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        return rules  # no file yet, or unreadable: the defaults apply
    if isinstance(saved, dict):
        for k in rules:
            if k in saved:
                rules[k] = saved[k]
    return rules


def save_rules(data_dir: Path, rules: dict[str, Any]) -> None:
    path = rules_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rules, indent=2))


def _sender_address(sender: str | None) -> str:
    return parseaddr(sender or "")[1].lower()


def _domain_matches(address: str, domains: list[str]) -> bool:
    domain = address.rsplit("@", 1)[-1] if "@" in address else ""
    return any(domain == d.lower() or domain.endswith("." + d.lower()) for d in domains)


def blocked_reason(msg: dict[str, Any], rules: dict[str, Any]) -> str | None:
    """Why this message is hidden, or None if it should be shown."""
    address = _sender_address(msg.get("from"))
    allowed = {a.lower() for a in rules.get("allow_senders", [])}
    if address and address in allowed:
        return None
    if address and address in {a.lower() for a in rules.get("block_senders", [])}:
        return "blocked sender"
    if address and _domain_matches(address, rules.get("block_domains", [])):
        return "blocked domain"
    subject = (msg.get("subject") or "").lower()
    if any(w.lower() in subject for w in rules.get("block_subject_words", []) if w):
        return "blocked subject word"
    if rules.get("block_marketing"):
        if _MARKETING_LABELS & set(msg.get("labels") or []):
            return "marketing or social"
        if msg.get("list_unsubscribe"):
            return "bulk mail (has unsubscribe link)"
    return None


def apply_filter(messages: list[dict[str, Any]], rules: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """(messages to show, how many were hidden)."""
    kept = [m for m in messages if blocked_reason(m, rules) is None]
    return kept, len(messages) - len(kept)


def describe(rules: dict[str, Any]) -> str:
    lines = [f"Hiding marketing and social mail: {'yes' if rules['block_marketing'] else 'no'}"]
    labels = {
        "block_domains": "Hidden domains",
        "block_senders": "Hidden senders",
        "block_subject_words": "Hidden subject words",
        "allow_senders": "Always shown",
    }
    for key in _LIST_KEYS:
        items = rules.get(key) or []
        lines.append(f"{labels[key]}: {', '.join(items) if items else 'none'}")
    return "\n".join(lines)


def update_rules(rules: dict[str, Any], action: str, value: str | None = None) -> tuple[dict[str, Any], str]:
    """Apply one change. Returns the new rules and a short message for the person."""
    value = (value or "").strip().lower()
    if action == "show":
        return rules, describe(rules)
    if action == "marketing_on":
        rules["block_marketing"] = True
        return rules, "Marketing and social mail will be hidden."
    if action == "marketing_off":
        rules["block_marketing"] = False
        return rules, "Marketing and social mail will be shown."

    list_for = {
        "block_domain": "block_domains",
        "block_sender": "block_senders",
        "block_subject": "block_subject_words",
        "allow_sender": "allow_senders",
    }
    if action in list_for:
        if not value:
            raise ValueError(f"'{action}' needs a value")
        key = list_for[action]
        if value not in rules[key]:
            rules[key].append(value)
        if action == "allow_sender":
            rules["block_senders"] = [s for s in rules["block_senders"] if s != value]
        if action == "block_sender":
            rules["allow_senders"] = [s for s in rules["allow_senders"] if s != value]
        return rules, f"Added '{value}' to {key.replace('_', ' ')}."
    if action == "remove":
        if not value:
            raise ValueError("'remove' needs a value")
        removed = []
        for key in _LIST_KEYS:
            before = len(rules[key])
            rules[key] = [x for x in rules[key] if x.lower() != value]
            if len(rules[key]) != before:
                removed.append(key)
        return rules, (f"Removed '{value}' from {', '.join(removed)}." if removed else f"'{value}' was not on any list.")
    raise ValueError(f"unknown action '{action}'")

"""The emailed brief: cards per section, a stats row, and two simple charts.

Built from plain tables and inline styles, with no images, scripts or external fonts, so it
renders the same in Gmail, Outlook and on phones. The charts are bars made of table cells."""

from __future__ import annotations

import html
import re
from typing import Any

from gabe.markdown_email import to_html

FONT = "-apple-system,Segoe UI,Helvetica,Arial,sans-serif"
INK = "#1f2328"
MUTED = "#64748b"
BRAND = "#2563eb"

SECTION_COLOURS = {
    "Emails": "#2563eb",
    "Today's meetings": "#16a34a",
    "Key meetings and milestones": "#16a34a",
    "Today's tasks": "#ea580c",
    "Due in the next 7 days": "#ea580c",
    "Overdue": "#dc2626",
    "Overdue backlog": "#dc2626",
    "In case you missed it": "#9333ea",
    "Quick Action": "#0d9488",
}
DEFAULT_COLOUR = "#64748b"

_HEADER = re.compile(r"^\s*\*\*(.+?)\*\*:?\s*$")
_FOOTER = re.compile(r"^\s*_You can change")


def sections_of(md: str) -> tuple[list[tuple[str, str]], str]:
    """(section name, markdown body) in order, and the footer line if there is one."""
    sections: list[tuple[str, list[str]]] = []
    footer = ""
    for line in md.splitlines():
        if _FOOTER.match(line):
            footer = line.strip().strip("_")
            continue
        if line.strip() == "---":
            continue
        if m := _HEADER.match(line):
            sections.append((m.group(1), []))
        elif sections:
            sections[-1][1].append(line)
        elif line.strip():
            sections.append(("", [line]))
    return [(name, "\n".join(body).strip()) for name, body in sections], footer


def bars(rows: list[tuple[str, int]], colour: str) -> str:
    """Horizontal bars, one per row, scaled to the largest value. Returns HTML."""
    peak = max((v for _, v in rows), default=0) or 1
    cells = []
    for label, value in rows:
        pct = max(round(100 * value / peak), 3) if value else 0
        cells.append(
            "<tr>"
            f'<td style="width:110px;font:13px/20px {FONT};color:{MUTED};padding:4px 10px 4px 0">{html.escape(label)}</td>'
            '<td style="padding:4px 0">'
            '<div style="background:#e8edf5;border-radius:6px;height:12px;font-size:0;line-height:0">'
            f'<div style="background:{colour};border-radius:6px;height:12px;width:{pct}%"></div>'
            "</div></td>"
            f'<td style="width:36px;text-align:right;font:600 13px/20px {FONT};color:{INK};padding:4px 0 4px 10px">{value}</td>'
            "</tr>"
        )
    return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-collapse:collapse">{"".join(cells)}</table>')


def _tile(value: int, label: str, colour: str) -> str:
    return ('<td style="width:33%;padding:0 4px">'
            '<div style="background:#ffffff;border-radius:12px;padding:14px 8px;text-align:center;'
            f'border-top:4px solid {colour}">'
            f'<div style="font:700 26px/30px {FONT};color:{INK}">{value}</div>'
            f'<div style="font:12px/16px {FONT};color:{MUTED};margin-top:4px">{label}</div>'
            "</div></td>")


def _body_html(body_md: str) -> str:
    """Section text as real bullets, each with room around it, so items read as a list."""
    as_list = re.sub(r"^\s*•\s*", "- ", body_md, flags=re.MULTILINE)
    rendered = to_html(as_list)
    return rendered.replace("<li>", '<li style="margin:0 0 10px">')


def _card(heading: str, body_html: str, colour: str) -> str:
    title = (f'<div style="font:700 15px/20px {FONT};color:{INK};margin:0 0 10px;'
             f'border-left:4px solid {colour};padding-left:10px">{html.escape(heading)}</div>') if heading else ""
    return ('<div style="background:#ffffff;border-radius:12px;padding:16px 18px;margin:0 0 12px">'
            f'{title}<div style="font:14px/21px {FONT};color:{INK}">{body_html}</div></div>')


def brief_email(md: str, title: str, label: str, stats: dict[str, Any]) -> str:
    """The full HTML email.

    `md` is the brief as written (Markdown). `stats` holds: meetings_by_day, a list of
    (label, count) for the next 7 days; open and done, checklist counts."""
    sections, footer = sections_of(md)
    meetings = stats.get("meetings_by_day") or []
    open_items = int(stats.get("open", 0))
    done_items = int(stats.get("done", 0))

    tiles = "".join([
        _tile(sum(n for _, n in meetings), "meetings, next 7 days", "#16a34a"),
        _tile(open_items, "open checklist items", "#ea580c"),
        _tile(done_items, "done this week", BRAND),
    ])

    charts = ""
    if any(n for _, n in meetings):
        charts += _card("Meetings, next 7 days", bars(meetings, "#16a34a"), "#16a34a")
    if open_items or done_items:
        charts += _card("Checklist progress", bars([("Done", done_items), ("Still open", open_items)], BRAND), BRAND)

    cards = "".join(
        _card(name, _body_html(body) if body else "", SECTION_COLOURS.get(name, DEFAULT_COLOUR))
        for name, body in sections
    )
    foot = (f'<div style="font:12px/18px {FONT};color:{MUTED};padding:6px 4px 0">{html.escape(footer)}</div>'
            if footer else "")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;background:#eef2f8;padding:20px 12px">
<div style="max-width:640px;margin:0 auto">
  <div style="background:{BRAND};background-image:linear-gradient(135deg,#1d4ed8,#7c3aed);border-radius:14px;padding:22px;color:#ffffff">
    <div style="font:13px/18px {FONT};opacity:.85">{html.escape(label)}</div>
    <div style="font:700 24px/30px {FONT};margin-top:4px">{html.escape(title)}</div>
  </div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:separate;border-spacing:0;margin:14px -4px 10px">
    <tr>{tiles}</tr>
  </table>
  {charts}
  {cards}
  {foot}
</div>
</body></html>"""

# Design

Gabe web app (`web/`). Operate-mode product UI for non-technical admin staff.

## Principle

A ledger, colour-coded. Pages are white and ruled like an operations log; each area of Gabe
owns one hue and uses it everywhere it appears: nav tile, page header tile, the rule under each
section head, row tiles, chips, activity dots and the page's primary button. Ink and hairlines
carry everything else. (Chosen from the mockups in `docs/mockups/ui-refresh.html`, option A2.)

## Colour

Tokens live in `web/src/styles.css` (`:root`, dark overrides under
`prefers-color-scheme` and `[data-theme="dark"]`).

| Area | Fill | Used for |
|---|---|---|
| Today | `--today` #ffc81a | home, daily brief |
| Ask Gabe | `--ask` #4d8dff | chat, focus ring, links |
| Approvals | `--approvals` #ff4fa3 | anything waiting for a person |
| Tasks | `--tasks` #2fd36b | tasks; also "done" / approve |
| Inbox | `--inbox` #16c7e8 | email |
| Notes | `--notes` #a983ff | memory |
| Activity | `--activity` #ff8a2b | audit log |
| Settings | `--settings` #b6e43a | settings |
| Agents | `--ink` (fill), `--bg` (text) | agents; ink, not a hue, because agents work across every area |
| Danger | `--danger` #ff5a4e | overdue, blocked, failed |

- Fills always carry `--on-fill` (near-black) text.
- Each hue has an `-ink` variant for text on grey (darker in light theme, the fill itself in dark).
- `data-area="<area>"` on any element sets `--hue`, `--hue-ink`, `--hue-soft`; components read those.
- Base: light theme is white throughout (`--bg` #ffffff, ink #1b2533, hairlines #e4e7eb) with a
  white rail split off by a 1px rule; dark theme is near-black (#15181d) with the same structure.
  Theme follows the system; the Light / Auto / Dark switch sits in the Settings page header.

Agents have colours too: Gabe blue, the briefing writer yellow, each specialist the colour of
the work it mostly does (tasks green, email cyan…), assigned in config order so existing
agents keep their colour when one is added. A specialist whose kind of work already has an agent
is neutral grey; it never borrows an unrelated area's hue.

## Agents view

`/agents`, in the last nav group. Top to bottom: a map (You → Gabe → specialists) where an edge
animates while work is being handed along it, and a Team list (one ruled row per agent: name,
what it's doing or its job, manager, done today, state; the row opens the agent's sheet). Under
900px the map is hidden and the Team list carries it. Jobs are given from the ask bar (below);
the timeline lanes live on Activity.

## Ask bar

On every page except Ask Gabe, above the page: a "To" picker (Gabe first, then every agent;
paused ones disabled), task attach, text, Send; "Write brief now" when the briefing writer is
picked. ⌘K / Ctrl+K focuses it. Sent to Gabe it opens the conversation; sent to an agent it
toasts with an Open action.

## Activity

Three views: "What was done" (default: everything except lookups that worked, see `LOOKUPS` in
`web/src/lib/tools.ts`, with a count of hidden lookups), "Every step" (the full audit log) and
"Only problems". An agent filter and an action filter. Above the log, "Today by agent": one
timeline lane per agent with one dot per action (coloured by action type; hollow red ring when
it was stopped), shown when no agent filter is set.

The agent sheet holds every per-agent control: pending approvals; freedom (linked to the company
rules); "Ask me before it", the same rows as the company switches, filled in by the freedom
preset; "Can work on", five toggles (Email, Calendar, Notes, Tasks, Slack) in their area colours;
model; recent jobs; and Pause / Remove in the footer. A row can be made stricter than the preset
but never looser than the company rules (looser choices are disabled). A stricter row is tinted
blue (`ask`) and the freedom shows a Custom chip; picking a preset clears the custom rows.
"More settings" (a disclosure) holds name, manager, job, instructions, the per-action checkboxes
and each action's own rule.

Settings stay visible without opening anything: every map node and Team row shows model · freedom
and one dot per kind of work it can do (area colours), and every row has a Pause / Resume button.
Hovering a map node shows a settings card beside it (pause, model, freedom, what it can do, "All
settings"); a click keeps it open until a click elsewhere or Escape. Changes there save at once
with a toast; the sheet holds the rest.

The FAQ bot is listed as the last Team row and has its own page at `/agents/faq`.

### Settings

Seven tabs: Company · Daily brief · Ask me before · Connections (Email, Calendar, other services) ·
Playbooks · What Gabe knows (notes, lilac) · Advanced (API key and usage, Claude Code, Updates).
Old tab addresses redirect.

Ask me before leads with a switch per kind of action (send email, meetings, Slack messages,
deletes, new agents, recurring jobs, setup), each with an area dot; a switch whose actions
disagree shows "Mixed". Below: "Stopped asking" (standing approvals, each with Ask again),
then the rules by type and the rule for every single action. Changes save as you go.

## Type

IBM Plex Sans Variable for everything (self-hosted via `@fontsource-variable/ibm-plex-sans`)
except the assistant's name beside the mark in the rail, which is the wordmark face: Manrope
Variable 800 (`--brand-font`, `@fontsource-variable/manrope`), `--text-lg`, -0.03em. Nothing else
uses Manrope. IBM Plex Mono (`--mono`) only for times, counts, dates and code. Page titles 28/600 over a 2px
ink rule; section heads 13/600 uppercase, tracked 0.05em, over a 2px rule in the area hue; body
14.5/1.5; meta 13. Tabular numerals everywhere. Six sizes only, as tokens: `--text-xs` 12,
`--text-sm` 13, `--text-md` 14.5, `--text-lg` 17, `--text-xl` 22, `--text-2xl` 28.

## Components

Panels are open, ruled sections (no box): a head underlined in its hue, rows below separated by
hairlines, flush with the head. Objects you act on share one bordered card rule (`.card`; raised fill, 1px line,
`--radius` 8px, no shadow): approvals (pink 2px outline while waiting), letters, board cards,
notes (tinted lilac), the agent map, mailbox lists. Chips are small `--radius-sm` labels, soft or
solid. Floating surfaces (menus, the agent settings card, tiles) use `--radius-lg` 12px. Three
radii only: 5 / 8 / 12. Segmented controls, side sheets for create/edit (no modals),
toasts bottom-right. Buttons: `--radius-sm`, default outlined, `btn-primary` in the area hue,
`btn-go` green for approve. Spacing comes from a 4 / 8 / 12 / 16 / 24 scale; one-off spacing
uses the utility classes at the end of `styles.css`, not inline styles. Inline styles are only for
values computed at runtime (map positions, timeline offsets).

Today is the home screen (`/`) and the only place approvals are decided (there is no Approvals
page; `/approvals` and `/inbox` redirect here). "Needs you" (pink) opens the first waiting
approval, question or follow-up in full; the others are one row each (pink tile for approvals,
blue for questions, cyan for email replies, green for tasks, yellow for meetings to prepare)
that open in its place, followed by task and connection rows with a hue tile. Follow-ups come
from the brief and from email sorting: a reply carries an editable draft (Send, Save as draft,
Dismiss), a task needs only an owner (Add task), a meeting hands Gabe the preparing. The head
count is everything waiting there; the count on Today in the rail is the approvals alone. Left column: Needs you, Daily brief. Right column: Today's calendar,
Email (cyan; "Needs reply" / "All" from Inbox triage, a "Sort" button, each email opens in a
sheet to draft a reply). The brief's date appears once, in its picker; the brief's own title
line is not rendered.

## Copy

Terse. Labels and buttons carry meaning; no explanatory subtitles or helper paragraphs.
Tool names, IDs and config keys are always translated (`web/src/lib/tools.ts`).

## Brand

The mark is the category's own form, drawn to the standard of the apps beside it in the Dock: a
white tile (#ffffff to #eef0f5, 824 on the 1024 macOS grid, rx 186, hairline edge) holding a
geometric single-storey g (stroke 100) and a four-point spark, both in one violet-to-blue gradient
(#7a5cff to #2f97ff). The gradient belongs to the mark only; the UI keeps its area hues, and the
tile stays white in both themes. (Chosen over a dated rubber stamp and a sign-here flag; the
rounds are in `docs/mockups/brand-directions.html` and `docs/mockups/brand-mark.html`.)

| File | Use |
|---|---|
| `packaging/icon.svg` | Master, 32 pt and up; baked macOS shadow |
| `packaging/icon-small.svg` | 16 pt: the g alone, x1.2, stroke 112, no spark |
| `packaging/make_icons.sh` | Renders `Gabe.icns` and `Gabe.ico` from the two masters (Windows frames cropped to the tile, no shadow) |
| `web/public/favicon.svg` | Small master cropped to the tile |
| `web/src/components/BrandMark.tsx` | The tile in the app: 28px beside the assistant's name, with a 1px `--rail-line` ring so the white tile holds on the white rail |
| `brand/gabe-wordmark.svg`, `-light` | "Gabe" outlined in Manrope 800, -0.03em, #1b2533 / #f2f3f6 |
| `brand/gabe-lockup.svg`, `-dark` | Tile, gap 0.28 x tile, name at tile height |
| `brand/gabe-lockup-stacked.svg`, `-dark` | Tile over the name at 0.25 x tile, centred |

The rail's name stays live text (`assistant.name` is configurable per company); the outlined
wordmark is for places where the name is always Gabe.

## Layout

Rail (232px) + content (max 1240px). Nav groups: Today, Ask Gabe, Tasks, Activity · Agents,
Settings. Approvals, Inbox and Notes keep their hues but live inside other pages (Today,
Today, Settings). Under 900px the rail becomes a bottom tab bar (Today, Ask, Tasks, Activity,
More). Tasks is a single list (no board view).

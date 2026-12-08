from gabe.brief_email import bars, brief_email, sections_of

BRIEF = """**Emails**
• **Lorraine Curham** — updated invite, needs a reply

---

**Today's meetings**
• **09:30–09:45**  Shea x Lorraine — with Lorraine Curham

---

**Today's tasks**
• None today.

---

_You can change what's in this brief any time, e.g. "show unread emails too"._
"""


def test_sections_are_split_in_order_without_dividers_or_footer():
    sections, footer = sections_of(BRIEF)
    assert [name for name, _ in sections] == ["Emails", "Today's meetings", "Today's tasks"]
    assert "---" not in "".join(body for _, body in sections)
    assert footer.startswith("You can change")


def test_each_section_becomes_its_own_card_with_a_colour():
    html_out = brief_email(BRIEF, "Your day", "Monday 7 December 2026", {"open": 2, "done": 1})
    assert html_out.count("border-radius:12px") >= 3
    assert "#2563eb" in html_out and "#16a34a" in html_out  # emails and meetings colours
    assert "**" not in html_out  # markdown is rendered, not left as symbols


def test_stats_show_as_tiles_and_charts():
    html_out = brief_email(BRIEF, "Your day", "Monday 7 December 2026", {
        "meetings_by_day": [("Mon 07 Dec", 3), ("Tue 08 Dec", 1)], "open": 2, "done": 1})
    assert "meetings, next 7 days" in html_out
    assert "Meetings, next 7 days" in html_out and "Checklist progress" in html_out
    assert ">4<" in html_out  # 3 + 1 meetings in the tile


def test_no_charts_when_there_is_nothing_to_chart():
    html_out = brief_email(BRIEF, "Your day", "Monday", {"meetings_by_day": [], "open": 0, "done": 0})
    assert "Checklist progress" not in html_out
    assert "Meetings, next 7 days" not in html_out


def test_bars_scale_to_the_largest_value():
    html_out = bars([("Mon", 4), ("Tue", 2)], "#000000")
    assert "width:100%" in html_out and "width:50%" in html_out


def test_text_is_escaped_in_the_email():
    html_out = brief_email("**Emails**\n• <script>x</script>", "Your day", "<b>Mon</b>", {})
    assert "<script>x</script>" not in html_out
    assert "&lt;script&gt;" in html_out

from gabe.slack_chat import to_slack


def test_bold_and_headings_become_slack_bold():
    md = "## Your day\n**Top of mind**: one thing"
    assert to_slack(md) == "*Your day*\n*Top of mind*: one thing"


def test_links_become_slack_links():
    assert to_slack("See [the FAQ](https://example.com/faq).") == "See <https://example.com/faq|the FAQ>."


def test_plain_text_is_unchanged():
    text = "- 09:45 Shea x Kyle x Lorraine\n- 12:30 Lunch"
    assert to_slack(text) == text

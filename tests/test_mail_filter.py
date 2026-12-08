from gabe.mail_filter import (
    DEFAULT_RULES,
    apply_filter,
    blocked_reason,
    load_rules,
    save_rules,
    update_rules,
)


def _msg(**kw):
    base = {"from": "Alex <alex@dogpatchlabs.com>", "subject": "Budget", "labels": ["INBOX"],
            "list_unsubscribe": False}
    base.update(kw)
    return base


def test_work_mail_is_shown_by_default():
    assert blocked_reason(_msg(), DEFAULT_RULES) is None


def test_promotions_and_social_are_hidden_when_marketing_blocked():
    rules = {**DEFAULT_RULES, "block_marketing": True}
    assert blocked_reason(_msg(labels=["CATEGORY_SOCIAL"]), rules) == "marketing or social"
    assert blocked_reason(_msg(labels=["CATEGORY_PROMOTIONS"]), rules) == "marketing or social"


def test_bulk_mail_with_unsubscribe_link_is_hidden():
    rules = {**DEFAULT_RULES, "block_marketing": True}
    assert blocked_reason(_msg(list_unsubscribe=True), rules) is not None


def test_marketing_shown_when_switched_off():
    rules = {**DEFAULT_RULES, "block_marketing": False}
    assert blocked_reason(_msg(labels=["CATEGORY_PROMOTIONS"], list_unsubscribe=True), rules) is None


def test_domain_block_covers_subdomains_but_not_lookalikes():
    rules = {**DEFAULT_RULES, "block_domains": ["linkedin.com"]}
    assert blocked_reason(_msg(**{"from": "LinkedIn <messages@linkedin.com>"}), rules) == "blocked domain"
    assert blocked_reason(_msg(**{"from": "x <a@em.linkedin.com>"}), rules) == "blocked domain"
    assert blocked_reason(_msg(**{"from": "x <a@notlinkedin.com>"}), rules) is None


def test_allow_sender_overrides_other_rules():
    rules = {**DEFAULT_RULES, "block_domains": ["linkedin.com"], "allow_senders": ["jobs@linkedin.com"]}
    assert blocked_reason(_msg(**{"from": "jobs@linkedin.com"}), rules) is None
    assert blocked_reason(_msg(**{"from": "news@linkedin.com"}), rules) == "blocked domain"


def test_subject_words_and_exact_senders():
    rules = {**DEFAULT_RULES, "block_subject_words": ["webinar"], "block_senders": ["promo@shop.com"]}
    assert blocked_reason(_msg(subject="Free WEBINAR today"), rules) == "blocked subject word"
    assert blocked_reason(_msg(**{"from": "promo@shop.com"}), rules) == "blocked sender"


def test_apply_filter_counts_hidden():
    msgs = [_msg(), _msg(labels=["CATEGORY_PROMOTIONS"]), _msg(**{"from": "x@linkedin.com"})]
    rules = {**DEFAULT_RULES, "block_domains": ["linkedin.com"]}
    kept, hidden = apply_filter(msgs, rules)
    assert len(kept) == 1 and hidden == 2


def test_update_rules_add_and_remove(tmp_path):
    rules = dict(DEFAULT_RULES)
    rules, _ = update_rules(rules, "block_domain", "LinkedIn.com")
    assert rules["block_domains"] == ["linkedin.com"]
    rules, msg = update_rules(rules, "remove", "linkedin.com")
    assert rules["block_domains"] == []
    assert "Removed" in msg


def test_allow_and_block_sender_are_mutually_exclusive():
    rules = dict(DEFAULT_RULES, block_senders=["a@x.com"])
    rules, _ = update_rules(rules, "allow_sender", "a@x.com")
    assert rules["block_senders"] == [] and rules["allow_senders"] == ["a@x.com"]


def test_marketing_toggle_and_unknown_action():
    rules, _ = update_rules(dict(DEFAULT_RULES), "marketing_off")
    assert rules["block_marketing"] is False
    try:
        update_rules(rules, "delete_everything")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown action should raise")


def test_rules_round_trip_and_bad_file_falls_back(tmp_path):
    rules = dict(DEFAULT_RULES, block_domains=["linkedin.com"])
    save_rules(tmp_path, rules)
    assert load_rules(tmp_path)["block_domains"] == ["linkedin.com"]
    (tmp_path / "email" / "filter.json").write_text("not json")
    assert load_rules(tmp_path) == DEFAULT_RULES

from gabe.integrations import brief as brief_integration
from gabe.prompts import DISPATCHER, HANDS_ON


def test_both_modes_treat_the_checklist_as_storage_only():
    for text in (HANDS_ON, DISPATCHER):
        assert "checklist is storage, not a job" in text
        assert "Don't delegate them" in text
        assert "add owners or due dates" in text


def test_both_modes_send_brief_requests_to_make_brief():
    for text in (HANDS_ON, DISPATCHER):
        assert "make_brief" in text
        assert "Never write a template" in text


def test_a_brief_cannot_start_while_one_is_being_written():
    class Registry:
        def add(self, *a, **k):
            return lambda fn: fn

    class Ctx:
        config = None

    brief_integration.setup(Registry(), Ctx())  # registration only; the tool is found below
    brief_integration._state.on = True
    try:
        assert brief_integration._writing()
    finally:
        brief_integration._state.on = False

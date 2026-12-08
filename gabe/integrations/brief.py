"""Lets Gabe's chat write the daily or weekly brief when the person asks, using the same run the
scheduler and the command line use.

How the brief reaches the person depends on their delivery choice (preferences, "delivery"):
- "email" (the default): the brief is emailed, and chat only says it's on its way.
- "chat": the brief is posted in chat, in full, so the chat model never repeats it.
The first time someone asks for a brief and hasn't chosen yet, Gabe asks which they want first."""

from __future__ import annotations

import threading

from gabe.tools.registry import Risk, ToolRegistry, schema

_state = threading.local()

READY = "The brief is written and will be shown in full. Don't repeat it; say one short line instead."
ASK_DELIVERY = ("The person hasn't chosen how they want briefs yet. Ask them, in one short question, whether "
                "they want briefs by email or in chat. Once they answer, save it with preferences_set "
                "(action 'delivery', value 'email' or 'chat'), then call make_brief again. Don't write a brief yet.")


def _writing() -> bool:
    return getattr(_state, "on", False)


def set_last_brief(text: str) -> None:
    """Called by the briefing once a brief is written, on the thread that wrote it."""
    _state.last = getattr(_state, "last", []) + [text]


def take_last_briefs() -> list[str]:
    """The briefs written on this thread since the last call, in the order written. Clears them."""
    briefs = getattr(_state, "last", [])
    _state.last = []
    return briefs


def setup(registry: ToolRegistry, ctx) -> None:
    from gabe.integrations.preferences import load_prefs

    @registry.add(
        "make_brief",
        "Write the person's brief now. Use weekly=false for today's daily brief, and weekly=true for the "
        "weekly brief. Whenever they ask for a brief, call this straight away, without asking first, and "
        "call it only once per request. The brief is delivered to them as their delivery choice says "
        "(by email, or in chat in full), so don't write it or repeat it yourself.",
        schema({"weekly": {"type": "boolean", "description": "true for the weekly brief."}}, []),
        Risk.WRITE,
        "brief",
    )
    def make_brief(weekly: bool = False) -> str:
        if _writing():
            return "A brief is already being written. Wait for it to finish."
        delivery = load_prefs(ctx.data_dir)["delivery"]
        if delivery is None:
            return ASK_DELIVERY
        from gabe.briefing import email_briefing, run_briefing

        _state.on = True
        try:
            text, _path = run_briefing(ctx.config, weekly=bool(weekly))
        except Exception as e:
            return f"The brief couldn't be written: {e or type(e).__name__}."
        finally:
            _state.on = False
        if delivery == "email":
            take_last_briefs()  # emailed, so it isn't also posted in chat
            try:
                sent_to = email_briefing(ctx.config, text, weekly=bool(weekly))
            except Exception as e:
                return f"The brief was written but couldn't be emailed: {e or type(e).__name__}."
            if not sent_to:
                return ("That brief was already emailed a moment ago, so it wasn't sent again. "
                        "Tell the person it's in their inbox.")
            return f"The {'weekly' if weekly else 'daily'} brief was emailed to {', '.join(sent_to)}."
        return READY

"""Unit tests for the follow-up template resolver (pure functions, no DB).

These lock in the contract behind Settings → SMS → "Auto-Reply Templates": which
template applies to a lead, and how its message/delay are read. The scheduler
(delay) and the worker (message) both go through resolve_followup_template, so
they can never disagree about which template a lead gets.
"""

from app.domain.services.followup_templates import (
    render_followup_message,
    resolve_followup_template,
    template_delay_minutes,
    template_message,
)

META = {"message": "Hi {first_name}, this is Sarah. Weekdays or weekends?", "delay_minutes": 1}
BOOKING = {"message": "Hi {first_name}, you were about to register.", "delay_minutes": 2}
VOICE = {"message": "Hi, we just missed your call.", "delay_minutes": 2}
CHAT = {"message": "Thanks for chatting on our site!", "delay_minutes": 3}

SETTINGS = {
    "followup_enabled": True,
    "followup_subject_templates": {
        "Get In Touch": {"message": "Hi {first_name}, saw your request.", "delay_minutes": 1},
        "__chatbot_default": CHAT,
        "__voice_call_default": VOICE,
        "Email Capture from Booking Page": BOOKING,
        "New Lead from Meta Lead Form Ad": META,
    },
}


def test_subject_phrase_matches_prefix_case_insensitively_ignoring_reply_markers():
    key, data = resolve_followup_template(
        SETTINGS, {"source": "email", "email_subject": "Re: FWD:  NEW LEAD FROM META LEAD FORM AD"}
    )
    assert key == "New Lead from Meta Lead Form Ad"
    assert data is META


def test_subject_phrase_must_be_a_prefix_not_a_substring():
    # A short/sloppy key ("x") must not fire on any subject that merely contains it
    # (tenant 1 has exactly such a leftover key in production).
    settings = {"followup_subject_templates": {"x": {"message": "x"}, "New Lead from ConvoPro": {"message": "real"}}}
    assert resolve_followup_template(settings, {"email_subject": "Get In Touch - Alex Rivera"}) == (None, None)
    assert resolve_followup_template(settings, {"email_subject": "Something New Lead from ConvoPro"}) == (None, None)
    key, _ = resolve_followup_template(settings, {"email_subject": "New Lead from ConvoPro: Alex"})
    assert key == "New Lead from ConvoPro"


def test_subject_phrase_matches_as_prefix_of_longer_subject():
    key, _ = resolve_followup_template(
        SETTINGS,
        {"source": "email", "email_subject": "Email Capture from Booking Page - a@b.com - Adult Level 1"},
    )
    assert key == "Email Capture from Booking Page"


def test_longest_matching_phrase_wins():
    settings = {"followup_subject_templates": {"New Lead": {"message": "short"}, "New Lead from Meta": {"message": "long"}}}
    key, data = resolve_followup_template(settings, {"email_subject": "New Lead from Meta Lead Form Ad"})
    assert key == "New Lead from Meta"
    assert data == {"message": "long"}


def test_subject_match_beats_source_default():
    key, _ = resolve_followup_template(
        SETTINGS, {"source": "voice_call", "email_subject": "Get In Touch form"}
    )
    assert key == "Get In Touch"


def test_normalize_subject_strips_stacked_markers():
    from app.domain.services.followup_templates import normalize_subject

    assert normalize_subject("  Re: Fwd: FW: Get In Touch ") == "get in touch"
    assert normalize_subject(None) == ""
    assert normalize_subject("Re:") == ""


def test_source_default_used_when_no_subject_matches():
    key, data = resolve_followup_template(SETTINGS, {"source": "voice_call"})
    assert key == "__voice_call_default"
    assert data is VOICE

    key, data = resolve_followup_template(
        SETTINGS, {"source": "chatbot", "email_subject": "Something unrelated"}
    )
    assert key == "__chatbot_default"
    assert data is CHAT


def test_source_default_keys_never_match_subjects():
    # A subject that literally contains "__voice_call_default" must not pick it up
    # via the phrase path; only the source path selects "__*_default" keys.
    key, _ = resolve_followup_template(
        SETTINGS, {"source": "email", "email_subject": "__voice_call_default"}
    )
    assert key is None


def test_nothing_configured_returns_none():
    assert resolve_followup_template(None, {"source": "email", "email_subject": "x"}) == (None, None)
    assert resolve_followup_template({}, {"source": "email"}) == (None, None)
    assert resolve_followup_template({"followup_subject_templates": {}}, {"source": "email"}) == (None, None)
    assert resolve_followup_template(SETTINGS, None) == (None, None)
    assert resolve_followup_template(SETTINGS, {"source": "sms", "email_subject": "Unrelated"}) == (None, None)


def test_blank_and_non_string_keys_are_ignored():
    settings = {"followup_subject_templates": {"": {"message": "blank"}, "  ": {"message": "ws"}, 7: {"message": "int"}}}
    assert resolve_followup_template(settings, {"email_subject": "anything"}) == (None, None)


def test_template_message_supports_dict_and_legacy_string():
    assert template_message({"message": "hello", "delay_minutes": 1}) == "hello"
    assert template_message("legacy text") == "legacy text"
    assert template_message({"message": "   "}) is None
    assert template_message({"delay_minutes": 1}) is None
    assert template_message(None) is None


def test_template_delay_minutes_only_from_dict_with_valid_number():
    assert template_delay_minutes({"message": "m", "delay_minutes": 2}) == 2
    assert template_delay_minutes({"message": "m", "delay_minutes": 0}) == 0
    assert template_delay_minutes({"message": "m", "delay_minutes": 2.0}) == 2
    assert template_delay_minutes({"message": "m"}) is None
    assert template_delay_minutes({"message": "m", "delay_minutes": -1}) is None
    assert template_delay_minutes({"message": "m", "delay_minutes": True}) is None
    assert template_delay_minutes({"message": "m", "delay_minutes": "5"}) is None
    assert template_delay_minutes("legacy") is None


def test_render_fills_name_placeholders():
    assert render_followup_message("Hi {first_name} ({name})!", "Chrissy Jacks-Jones") == "Hi Chrissy (Chrissy Jacks-Jones)!"
    assert render_followup_message("Hi {first_name}!", None) == "Hi there!"
    assert render_followup_message("Hi {first_name}!", "   ") == "Hi there!"
    assert render_followup_message("No placeholders", "Any Name") == "No placeholders"

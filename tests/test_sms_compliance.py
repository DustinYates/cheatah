"""Tests for SMS compliance handling."""

import pytest

from app.domain.services.compliance_handler import ComplianceHandler


def test_stop_keyword_detection():
    """Test STOP keyword detection."""
    handler = ComplianceHandler()
    
    result = handler.check_compliance("STOP")
    assert result.action == "stop"
    assert not result.is_compliant
    assert result.response_message is not None
    
    result = handler.check_compliance("stopall")
    assert result.action == "stop"
    
    result = handler.check_compliance("unsubscribe")
    assert result.action == "stop"


def test_help_keyword_detection():
    """Test HELP keyword detection."""
    handler = ComplianceHandler()
    
    result = handler.check_compliance("HELP")
    assert result.action == "help"
    assert result.is_compliant
    assert result.response_message is not None
    
    result = handler.check_compliance("info")
    assert result.action == "help"


def test_opt_in_keyword_detection():
    """Test OPT-IN keyword detection."""
    handler = ComplianceHandler()
    
    result = handler.check_compliance("START")
    assert result.action == "opt_in"
    assert result.is_compliant
    
    result = handler.check_compliance("yes")
    assert result.action == "opt_in"


def test_normal_message():
    """Test normal message (no compliance keywords)."""
    handler = ComplianceHandler()

    result = handler.check_compliance("Hello, I have a question about pricing")
    assert result.action == "allow"
    assert result.is_compliant
    assert result.response_message is None


# Real tenant-3 replies (Nov 2026) that substring matching misread: "end" is
# inside "Weekends", so parents answering "when works?" were unsubscribed and
# dropped from their drip; "start"/"yes" inside a sentence swallowed the reply.
@pytest.mark.parametrize("message", [
    "Weekends",
    "Weekends but can do weekdays after 5",
    "Can you send me the schedule?",
    "We'd like to attend the Saturday class",
    "I would love to start, as soon as possible, but we are waiting for funds",
    "Yes, we are interested in the weekend lessons",
    "Is there any info on pricing?",
    "Could you help me pick a level?",
    "That was quite helpful",
    "My friend recommended you",
])
def test_keyword_inside_a_sentence_is_not_a_keyword(message):
    handler = ComplianceHandler()
    assert handler.check_compliance(message).action == "allow"
    assert not handler.is_stop_keyword(message)
    assert not handler.is_help_keyword(message)


# Variants Telnyx recorded as genuine carrier opt-outs ("Stop " has a trailing space).
@pytest.mark.parametrize("message", ["STOP", "Stop ", "stop.", " Stop!", "END", "Cancel", "Unsubscribe", "QUIT"])
def test_whole_message_stop_keyword_variants(message):
    handler = ComplianceHandler()
    assert handler.check_compliance(message).action == "stop"
    assert handler.is_stop_keyword(message)


def test_natural_language_opt_out_still_caught_by_dnc():
    """Exact keyword matching must not lose sentence-form opt-outs."""
    handler = ComplianceHandler()
    assert handler.check_compliance("Please stop texting me").action == "dnc"
    assert handler.check_compliance("remove my number").action == "dnc"

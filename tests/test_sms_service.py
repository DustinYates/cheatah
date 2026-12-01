"""Tests for SMS service."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.domain.services.sms_service import SmsService


@pytest.fixture
def sms_service():
    """Create SmsService with mocked LLM dependencies."""
    mock_session = AsyncMock()
    # Mock execute to return an enabled SMS config
    mock_sms_config = MagicMock()
    mock_sms_config.is_enabled = True
    mock_sms_config.stop_response = "You have been unsubscribed."
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_sms_config
    mock_session.execute = AsyncMock(return_value=mock_result)

    with patch('app.domain.services.chat_service.LLMOrchestrator'):
        service = SmsService(mock_session)
        service.chat_service.llm_orchestrator = MagicMock()
        service.chat_service.llm_orchestrator.generate = AsyncMock(return_value="Mock response")
        return service


@pytest.mark.asyncio
async def test_sms_service_opt_out_handling(sms_service):
    """Test SMS service handles STOP keyword."""
    # Mock DNC service to not block
    with patch('app.domain.services.sms_service.DncService') as MockDnc:
        MockDnc.return_value.is_blocked = AsyncMock(return_value=False)

        # Mock opt-in service - OptInService is created locally in process_inbound_sms
        with patch('app.domain.services.sms_service.OptInService') as MockOptInService:
            mock_instance = MockOptInService.return_value
            mock_instance.opt_out = AsyncMock()
            mock_instance.is_opted_in = AsyncMock(return_value=True)
            mock_instance.opt_in = AsyncMock()  # For auto opt-in

            result = await sms_service.process_inbound_sms(
                tenant_id=1,
                phone_number="+1234567890",
                message_body="STOP",
            )

            # Should call opt_out
            mock_instance.opt_out.assert_called_once()
            assert result.opt_in_status_changed


@pytest.mark.asyncio
async def test_sms_service_format_response():
    """Formatting strips markdown but does NOT cut a reply down to one segment.

    Regression: replies longer than 160 chars used to be reduced to the first
    sentence group that fit, which dropped the trailing follow-up question the
    prompt puts last (tenant 3, 2026-09-04). Carriers concatenate segments, so the
    only cap is MAX_SMS_LENGTH_LONG, applied at a sentence boundary.
    """
    with patch('app.domain.services.chat_service.LLMOrchestrator'):
        sms_service = SmsService(AsyncMock())

        formatted = sms_service._format_sms_response("**Hello** there, _friend_!")
        assert formatted == "Hello there, friend!"

        # 214 chars, ends with the question — must survive intact
        long_reply = (
            "Lessons are $35 per class, which is about $140 per month. There is also a "
            "one-time $60 registration fee. Which location works best for you: LA Fitness "
            "Cypress, LA Fitness Langham Creek, or 24 Hour Fitness Spring?"
        )
        assert len(long_reply) > SmsService.MAX_SMS_LENGTH
        assert sms_service._format_sms_response(long_reply) == long_reply

        # Beyond the concatenation cap: trimmed at a sentence boundary, never mid-sentence
        runaway = ("This sentence is here to pad the reply out. " * 45) + "Which day works best?"
        assert len(runaway) > SmsService.MAX_SMS_LENGTH_LONG
        trimmed = sms_service._format_sms_response(runaway)
        assert len(trimmed) <= SmsService.MAX_SMS_LENGTH_LONG
        assert trimmed.endswith("reply out.")

        # No sentence boundary at all: hard cut with an ellipsis
        blob = "x" * (SmsService.MAX_SMS_LENGTH_LONG + 50)
        cut = sms_service._format_sms_response(blob)
        assert len(cut) == SmsService.MAX_SMS_LENGTH_LONG and cut.endswith("...")

        # A cut that lands on the separator must keep the sentence's own punctuation
        # (regression: the split used to peel "." off into the separator token).
        for pad in range(0, 60):
            text = ("Lessons are held twice a week and each class is thirty minutes long.\n\n" * 22
                    + "Registration is open now and spots fill quickly so book soon" + " x" * pad + ".\n\nWhich day works best for you?")
            out = sms_service._format_sms_response(text)
            assert out[-1] in ".!?", (pad, out[-40:])

        # Smart punctuation is normalised so the reply stays GSM-7 (153-char segments)
        assert sms_service._format_sms_response("Don\u2019t worry \u2014 it\u2019s fine\u2026") == "Don't worry - it's fine..."

        # Any non-GSM character (emoji) halves the budget: cap at the UCS-2 limit
        emoji_reply = ("Swim lessons are fun. " * 40) + "\U0001F30A Which day works best?"
        assert len(emoji_reply) > SmsService.MAX_SMS_LENGTH_LONG_UCS2
        ucs2 = sms_service._format_sms_response(emoji_reply)
        assert len(ucs2) <= SmsService.MAX_SMS_LENGTH_LONG_UCS2 and ucs2.endswith("fun.")


class _PastComplianceGate(Exception):
    """Raised by the business-hours check: proves a message got past compliance."""


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["Yes", "START", "Weekends"])
async def test_opt_in_word_or_answer_reaches_the_reply_path(sms_service, message):
    """A bare "Yes" answers the AI's question; it must not be swallowed as an opt-in
    (the canned opt-in reply was never sent), and "Weekends" must not opt out."""
    sms_service._is_business_hours = AsyncMock(side_effect=_PastComplianceGate)
    with patch('app.domain.services.sms_service.DncService') as MockDnc, \
         patch('app.domain.services.sms_service.OptInService') as MockOptInService:
        MockDnc.return_value.is_blocked = AsyncMock(return_value=False)
        opt = MockOptInService.return_value
        opt.is_opted_in = AsyncMock(return_value=True)
        opt.opt_in = AsyncMock()
        opt.opt_out = AsyncMock()

        with pytest.raises(_PastComplianceGate):
            await sms_service.process_inbound_sms(
                tenant_id=3, phone_number="+1234567890", message_body=message,
            )
        opt.opt_out.assert_not_called()

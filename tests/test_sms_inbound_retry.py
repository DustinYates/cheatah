"""Inbound SMS must be safe to retry.

Cloud Tasks retries process_inbound_sms whenever it raises (e.g. Telnyx 403 on
send). On 2026-12-01 every retry stored the inbound text again plus a fresh,
unsent AI reply: one conversation showed 92 messages where the customer received 3.
"""

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.domain.services.sms_service import SmsService
from app.persistence.models.conversation import Message

EXT_ID = "40319ad8-0000-0000-0000-00001df8399b"
TO = "+13055550123"


def _inbound(msg_id=10, ext_id=EXT_ID):
    return Message(id=msg_id, role="user", content="Se llama Angel Dylan", sequence_number=msg_id,
                   message_metadata={"external_message_id": ext_id, "phone_number": TO})


def _reply(msg_id=11, in_reply_to=EXT_ID):
    return Message(id=msg_id, role="assistant", content="Gracias.", sequence_number=msg_id,
                   message_metadata={"provider_message_id": "tx-out-0", "in_reply_to": in_reply_to})


def _earlier():
    return Message(id=1, role="user", content="Hola", sequence_number=1, message_metadata=None)


async def _run(history, send_side_effect=None, store_side_effect=None):
    """Run process_inbound_sms for EXT_ID with everything outside it mocked."""
    service = SmsService.__new__(SmsService)
    service.session = AsyncMock()
    service.compliance_handler = MagicMock()
    service.compliance_handler.check_compliance.return_value = MagicMock(action="allow")
    service.intent_detector = MagicMock()
    service.intent_detector.detect_intent.return_value = MagicMock(intent="general", confidence=0.1)
    service.escalation_service = MagicMock(check_and_escalate=AsyncMock(return_value=None))
    service.chat_service = MagicMock(_process_chat_core=AsyncMock(return_value=("Gracias por escribir.", 5)))
    service.prompt_service = MagicMock()
    service._get_sms_config = AsyncMock(return_value=MagicMock(is_enabled=True, business_hours_enabled=False))
    service._get_or_create_sms_conversation = AsyncMock(return_value=MagicMock(id=7529, source_conversation_id=None))
    service._get_lead_for_conversation = AsyncMock(return_value=None)
    service._capture_sms_lead = AsyncMock()
    service._check_and_fulfill_request = AsyncMock()
    service._check_and_notify_high_intent_lead = AsyncMock()

    conv_service = MagicMock(
        get_conversation_history=AsyncMock(return_value=list(history)),
        add_message=AsyncMock(side_effect=store_side_effect),
    )
    provider = MagicMock(send_sms=AsyncMock(
        side_effect=send_side_effect, return_value=MagicMock(message_id="tx-out-1"),
    ))
    factory = MagicMock(get_sms_provider=AsyncMock(return_value=provider))
    factory.get_sms_phone_number.return_value = "+12817679141"
    factory.get_webhook_path_prefix.return_value = "/telnyx"

    with ExitStack() as stack:
        stack.enter_context(patch("app.domain.services.sms_service.DncService")).return_value.is_blocked = AsyncMock(return_value=False)
        stack.enter_context(patch("app.domain.services.sms_service.OptInService")).return_value.is_opted_in = AsyncMock(return_value=True)
        stack.enter_context(patch("app.domain.services.conversation_service.ConversationService", return_value=conv_service))
        stack.enter_context(patch("app.infrastructure.notifications.NotificationService")).return_value.notify_owner_inbound_contact = AsyncMock()
        stack.enter_context(patch("app.domain.services.sms_service.TelephonyProviderFactory", return_value=factory))
        stack.enter_context(patch("app.domain.services.sms_service.SmsBurstDetector")).return_value.check_outbound_sms = AsyncMock(
            return_value=MagicMock(should_block=False, is_burst=False))
        try:
            result = await service.process_inbound_sms(
                tenant_id=3, phone_number=TO, message_body="Se llama Angel Dylan", external_message_id=EXT_ID,
            )
        except Exception as e:  # noqa: BLE001 - the caller asserts on it
            result = e
    return result, conv_service, provider, service


def _stored(conv_service, role):
    return [c for c in conv_service.add_message.call_args_list if c.args[2] == role]


@pytest.mark.asyncio
async def test_failed_send_stores_the_inbound_once_and_no_reply():
    result, conv, provider, _ = await _run([_earlier()], send_side_effect=RuntimeError("403 Forbidden"))

    assert isinstance(result, RuntimeError), "must still raise so Cloud Tasks retries the send"
    [inbound] = _stored(conv, "user")
    assert inbound.kwargs["metadata"]["external_message_id"] == EXT_ID
    assert _stored(conv, "assistant") == [], "an unsent reply must not appear on the dashboard"


@pytest.mark.asyncio
async def test_retry_reuses_the_stored_inbound_and_stamps_the_sent_reply():
    prior = _inbound()
    result, conv, provider, service = await _run([_earlier(), prior])

    assert _stored(conv, "user") == [], "the retry must not store the inbound text again"
    history_seen = service.chat_service._process_chat_core.call_args.kwargs["messages"]
    assert prior not in history_seen, "the model gets message_body separately; don't show it twice"
    provider.send_sms.assert_awaited_once()
    [reply] = _stored(conv, "assistant")
    assert reply.kwargs["metadata"] == {"provider_message_id": "tx-out-1", "in_reply_to": EXT_ID}
    assert result.message_sid == "tx-out-1"


@pytest.mark.asyncio
async def test_retry_after_the_reply_was_sent_does_nothing():
    result, conv, provider, service = await _run([_earlier(), _inbound(), _reply()])

    service.chat_service._process_chat_core.assert_not_awaited()
    provider.send_sms.assert_not_awaited()
    conv.add_message.assert_not_awaited()
    assert result.message_sid == "tx-out-0"


@pytest.mark.asyncio
async def test_a_reply_to_a_different_message_does_not_count_as_answered():
    other = "40319ad8-0000-0000-0000-000049466f31"
    result, conv, provider, _ = await _run([_inbound(10, other), _reply(11, in_reply_to=other)])

    provider.send_sms.assert_awaited_once()
    assert len(_stored(conv, "user")) == 1 and len(_stored(conv, "assistant")) == 1


@pytest.mark.asyncio
async def test_sent_but_storing_the_reply_fails_does_not_raise():
    """Raising after a successful send would make Cloud Tasks text the customer twice."""
    def store(tenant_id, conversation_id, role, content, metadata=None):
        if role == "assistant":
            raise RuntimeError("db connection lost")

    result, conv, provider, _ = await _run([_earlier()], store_side_effect=store)

    assert not isinstance(result, Exception)
    assert result.message_sid == "tx-out-1"
    provider.send_sms.assert_awaited_once()

"""Unit tests for DripCampaignService.advance_step's send-failure handling.

The step claim (current_step CAS) is committed BEFORE the SMS goes out, so what
happens when the send fails decides whether a Cloud Tasks retry re-sends the same
step or silently skips to the next one. Invariants:

  * Telnyx error response or connection never made (= not delivered) → hand the
    step back (current_step reverted) and schedule a fresh advance task for THIS
    step (status "deferred", 200). Without this, a persistent rejection walks the
    enrollment through every remaining step to "completed" with nothing delivered.
    If that scheduling fails, re-raise so Cloud Tasks retries instead.
  * Ambiguous failure (timeout = maybe delivered) → keep the claim, do NOT re-raise
    (a retry would advance), continue the sequence; nothing is stored.
  * Successful send → store the message, schedule the next step.

All DB access, providers and scheduling are mocked.
"""

import types
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy.dialects import postgresql

from app.domain.services import drip_campaign_service as dcs
from app.domain.services.drip_campaign_service import DripCampaignService

ENROLLMENT_ID = 5
TENANT_ID = 3
STEP_NUM = 2  # enrollment is on step 1; this run sends step 2


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://api.telnyx.com/v2/messages")
    resp = httpx.Response(status_code, request=req)
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=resp)


def _ok_send_result():
    r = MagicMock()
    r.message_id = "msg-1"
    return r


@pytest.fixture(autouse=True)
def _no_genai():
    """DripMessageService eagerly builds a Gemini client; stub it for every test."""
    with patch("app.domain.services.drip_campaign_service.DripMessageService") as M:
        M.return_value.render_template = MagicMock(return_value="step two text")
        yield


def _build_env(*, send_return=None, send_raises=None):
    """Service + mocks for a step-2 advance on an active 4-step campaign."""
    session = AsyncMock()
    claim_result = MagicMock()
    claim_result.rowcount = 1
    session.execute = AsyncMock(return_value=claim_result)
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    svc = DripCampaignService(session)

    enrollment = types.SimpleNamespace(
        id=ENROLLMENT_ID, tenant_id=TENANT_ID, campaign_id=1, lead_id=10,
        status="active", current_step=STEP_NUM - 1, context_data={"first_name": "Pat"},
        next_task_id="old-task", next_step_at=None, updated_at=None,
    )
    svc.enrollment_repo = MagicMock()
    svc.enrollment_repo.get_by_id = AsyncMock(return_value=enrollment)

    steps = [
        types.SimpleNamespace(step_number=n, delay_minutes=10 * n,
                              message_template=f"step {n}", check_availability=False,
                              fallback_template=None)
        for n in range(1, 5)
    ]
    campaign = types.SimpleNamespace(id=1, steps=steps)
    svc.campaign_repo = MagicMock()
    svc.campaign_repo.get_with_steps = AsyncMock(return_value=campaign)

    lead = types.SimpleNamespace(
        id=10, phone="+15551234567", name="Pat Lee", extra_data={"source": "email"},
        contact_id=None, conversation_id=None,
    )
    svc.lead_repo = MagicMock()
    svc.lead_repo.get_by_id = AsyncMock(return_value=lead)

    sms_config = MagicMock()
    sms_config.is_enabled = True
    sms_config.timezone = "UTC"
    sms_provider = MagicMock()
    if send_raises is not None:
        sms_provider.send_sms = AsyncMock(side_effect=send_raises)
    else:
        sms_provider.send_sms = AsyncMock(return_value=send_return)

    factory = MagicMock()
    factory.get_config = AsyncMock(return_value=sms_config)
    factory.get_sms_phone_number = MagicMock(return_value="+15559990000")
    factory.get_sms_provider = AsyncMock(return_value=sms_provider)
    factory.get_webhook_path_prefix = MagicMock(return_value="/telnyx")

    dnc = MagicMock()
    dnc.is_blocked = AsyncMock(return_value=False)
    optin = MagicMock()
    optin.is_opted_in = AsyncMock(return_value=True)

    conversation = MagicMock()
    conversation.id = 777
    conv_service = MagicMock()
    conv_service.create_conversation = AsyncMock(return_value=conversation)
    conv_service.add_message = AsyncMock()
    conv_repo = MagicMock()
    conv_repo.get_by_id = AsyncMock(return_value=None)

    unclaim = AsyncMock(return_value=True)
    schedule_step = AsyncMock(return_value="new-task")
    schedule_step_raw = AsyncMock(return_value="retry-task")
    svc._unclaim_step = unclaim
    svc._schedule_step = schedule_step
    svc._schedule_step_raw = schedule_step_raw

    stack = ExitStack()
    p = stack.enter_context
    p(patch.object(dcs, "TelephonyProviderFactory", return_value=factory))
    p(patch.object(dcs, "DncService", return_value=dnc))
    p(patch.object(dcs, "OptInService", return_value=optin))
    p(patch.object(dcs, "ConversationService", return_value=conv_service))
    p(patch(
        "app.persistence.repositories.conversation_repository.ConversationRepository",
        return_value=conv_repo,
    ))
    p(patch("app.workers.followup_worker._is_quiet_hours", return_value=False))

    mocks = dict(
        svc=svc, enrollment=enrollment, send_sms=sms_provider.send_sms,
        add_message=conv_service.add_message, unclaim=unclaim,
        schedule_step=schedule_step, schedule_step_raw=schedule_step_raw,
        session=session,
    )
    return stack, mocks


@pytest.mark.parametrize(
    "send_error",
    [
        _http_status_error(403),
        httpx.ConnectError("dns failure"),
        httpx.ConnectTimeout("tcp timeout"),
        httpx.PoolTimeout("pool exhausted"),
    ],
    ids=["telnyx-403", "connect-error", "connect-timeout", "pool-timeout"],
)
async def test_undelivered_send_hands_step_back_and_schedules_retry(send_error):
    """A Telnyx error response, or a connection that was never made = not
    delivered: revert the claim and schedule a fresh advance task for THIS step.
    Nothing stored, next step NOT scheduled, enrollment still active, 200 back to
    Cloud Tasks (no retry of the invoking task)."""
    stack, m = _build_env(send_raises=send_error)
    with stack:
        result = await m["svc"].advance_step(ENROLLMENT_ID)

    assert result["status"] == "deferred"
    assert result["reason"] == "send_rejected"
    assert result["step"] == STEP_NUM
    m["unclaim"].assert_awaited_once_with(ENROLLMENT_ID, STEP_NUM)
    m["schedule_step_raw"].assert_awaited_once_with(m["enrollment"], dcs.SEND_RETRY_DELAY_SECONDS)
    m["add_message"].assert_not_awaited()
    m["schedule_step"].assert_not_awaited()
    assert m["enrollment"].status == "active"


async def test_undelivered_send_with_failed_handback_continues_without_retry():
    """If the claim could not be reverted, a retry would skip to the next step, so
    do NOT schedule one: keep the sequence consistent, flag it, no re-raise."""
    stack, m = _build_env(send_raises=_http_status_error(403))
    m["unclaim"].return_value = False
    with stack:
        result = await m["svc"].advance_step(ENROLLMENT_ID)

    assert result["status"] == "uncertain"
    assert result["reason"] == "unclaim_failed"
    m["schedule_step_raw"].assert_not_awaited()
    m["add_message"].assert_not_awaited()
    m["schedule_step"].assert_awaited_once()


async def test_undelivered_send_reraises_when_retry_cannot_be_scheduled():
    """If we can't schedule our own retry, fall back to a Cloud Tasks retry of the
    invoking task by propagating the error (after handing the step back)."""
    stack, m = _build_env(send_raises=_http_status_error(403))
    m["schedule_step_raw"].return_value = None
    with stack:
        with pytest.raises(httpx.HTTPStatusError):
            await m["svc"].advance_step(ENROLLMENT_ID)

    m["unclaim"].assert_awaited_once_with(ENROLLMENT_ID, STEP_NUM)
    m["add_message"].assert_not_awaited()
    m["schedule_step"].assert_not_awaited()


@pytest.mark.parametrize(
    "send_error",
    [httpx.ReadTimeout("timed out"), httpx.RemoteProtocolError("conn closed"), RuntimeError("?")],
    ids=["read-timeout", "protocol-error", "unexpected"],
)
async def test_ambiguous_send_keeps_claim_and_continues_sequence(send_error):
    """A timeout might mean the SMS WAS delivered: keep the step consumed (no
    re-raise → no retry → no double-text), store nothing, schedule the next step."""
    stack, m = _build_env(send_raises=send_error)
    with stack:
        result = await m["svc"].advance_step(ENROLLMENT_ID)

    assert result["status"] == "uncertain"
    assert result["reason"] == "send_ambiguous"
    assert result["step"] == STEP_NUM
    assert result["message_id"] is None
    assert result["conversation_id"] is None
    m["unclaim"].assert_not_awaited()
    m["schedule_step_raw"].assert_not_awaited()
    m["add_message"].assert_not_awaited()
    m["schedule_step"].assert_awaited_once()
    assert m["enrollment"].status == "active"
    assert m["enrollment"].next_task_id == "new-task"


async def test_successful_send_stores_message_and_schedules_next():
    stack, m = _build_env(send_return=_ok_send_result())
    with stack:
        result = await m["svc"].advance_step(ENROLLMENT_ID)

    assert result == {
        "status": "success", "step": STEP_NUM, "message_id": "msg-1", "conversation_id": 777,
    }
    m["unclaim"].assert_not_awaited()
    m["add_message"].assert_awaited_once()
    assert m["add_message"].await_args.args[3] == "step two text"
    m["schedule_step"].assert_awaited_once()


async def test_unclaim_step_reverts_only_its_own_claim():
    """The hand-back UPDATE must target the claim (same enrollment, still on this
    step — but regardless of status, so a reply landing mid-send can't strand the
    unsent step) and set current_step back by exactly one — and must not bind an
    aware updated_at (naive column; onupdate fills it)."""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock(rowcount=1))
    session.commit = AsyncMock()
    svc = DripCampaignService(session)

    assert await svc._unclaim_step(ENROLLMENT_ID, STEP_NUM) is True

    stmt = session.execute.await_args.args[0]
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    params = compiled.params
    assert "UPDATE drip_enrollments SET current_step=" in sql
    # updated_at is allowed to appear via the model's onupdate (naive utcnow) but
    # must never be an aware value we bound ourselves (asyncpg rejects those).
    bound_updated_at = params.get("updated_at")
    assert bound_updated_at is None or getattr(bound_updated_at, "tzinfo", None) is None
    assert params["current_step"] == STEP_NUM - 1
    assert params["id_1"] == ENROLLMENT_ID
    assert params["current_step_1"] == STEP_NUM
    assert "status" not in sql.split("WHERE", 1)[1]
    session.commit.assert_awaited_once()


async def test_unclaim_step_no_match_does_not_raise():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock(rowcount=0))
    session.commit = AsyncMock()
    svc = DripCampaignService(session)

    assert await svc._unclaim_step(ENROLLMENT_ID, STEP_NUM) is False  # logs, must not raise


async def test_unclaim_step_failure_is_swallowed():
    """Hand-back is best-effort: a DB error here must not mask the send error."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=RuntimeError("db down"))
    svc = DripCampaignService(session)

    assert await svc._unclaim_step(ENROLLMENT_ID, STEP_NUM) is False  # must not raise

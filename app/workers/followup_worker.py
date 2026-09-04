"""Follow-up worker for processing scheduled SMS follow-up tasks."""

import logging
from datetime import datetime, time, timedelta, timezone
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.services.conversation_service import ConversationService
from app.domain.services.dnc_service import DncService
from app.domain.services.followup_message_service import FollowUpMessageService
from app.domain.services.followup_templates import (
    render_followup_message,
    resolve_followup_template,
    template_message,
)
from app.domain.services.opt_in_service import OptInService
from app.infrastructure.telephony.base import (
    UNDELIVERED_SEND_ERRORS,
    UNDELIVERED_SEND_RETRY_SECONDS,
    RecipientOptedOutError,
    describe_send_error,
)
from app.infrastructure.telephony.factory import TelephonyProviderFactory
from app.persistence.database import get_db
from app.persistence.models.lead import Lead
from app.persistence.models.tenant_sms_config import TenantSmsConfig
from app.persistence.repositories.lead_repository import LeadRepository
from app.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter()

# Fixed quiet hours: no outbound SMS between 9 PM and 8 AM in tenant timezone
QUIET_HOURS_START = time(21, 0)  # 9:00 PM
QUIET_HOURS_END = time(8, 0)    # 8:00 AM

# A claimed follow-up holds an in-progress lease for this long. A normal send takes
# well under a second; the lease only matters if a worker crashes mid-send, after
# which another attempt may re-claim and retry once the lease has expired.
FOLLOWUP_LEASE_TTL = timedelta(minutes=10)


class FollowUpTaskPayload(BaseModel):
    """Payload for follow-up processing task."""

    tenant_id: int
    lead_id: int
    phone_number: str


@router.post("/followup")
async def process_followup_task(
    request: Request,
    payload: FollowUpTaskPayload,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Process scheduled follow-up SMS task.

    This endpoint is called by Cloud Tasks after the configured delay.
    It initiates the outbound SMS conversation for lead qualification.
    """
    try:
        lead_repo = LeadRepository(db)
        lead = await lead_repo.get_by_id(payload.tenant_id, payload.lead_id)

        if not lead:
            logger.warning(f"Lead {payload.lead_id} not found for follow-up")
            return {"status": "skipped", "reason": "lead_not_found"}

        # Check if follow-up was already sent (prevent duplicate sends)
        if lead.extra_data and lead.extra_data.get("followup_sent_at"):
            logger.info(f"Follow-up already sent for lead {payload.lead_id}")
            return {"status": "skipped", "reason": "already_sent"}

        # Get SMS provider using factory
        factory = TelephonyProviderFactory(db)
        sms_config = await factory.get_config(payload.tenant_id)

        if not sms_config or not sms_config.is_enabled:
            logger.warning(f"SMS not enabled for tenant {payload.tenant_id}")
            return {"status": "skipped", "reason": "sms_not_enabled"}

        # Get the correct phone number based on provider
        from_phone = factory.get_sms_phone_number(sms_config)
        if not from_phone:
            logger.warning(f"No phone number configured for tenant {payload.tenant_id} (provider: {sms_config.provider})")
            return {"status": "skipped", "reason": "no_phone_number"}

        sms_provider = await factory.get_sms_provider(payload.tenant_id)
        if not sms_provider:
            logger.warning(f"Could not get SMS provider for tenant {payload.tenant_id}")
            return {"status": "skipped", "reason": "provider_not_configured"}

        # Check quiet hours - defer if outside allowed sending window
        defer_result = await _check_quiet_hours_and_defer(sms_config, payload)
        if defer_result is not None:
            return defer_result

        # Check Do Not Contact list - skip if blocked
        dnc_service = DncService(db)
        if await dnc_service.is_blocked(payload.tenant_id, phone=payload.phone_number):
            logger.info(f"DNC block - skipping follow-up for {payload.phone_number}")
            return {"status": "skipped", "reason": "do_not_contact"}

        # Check opt-in status
        opt_in_service = OptInService(db)
        is_opted_in = await opt_in_service.is_opted_in(payload.tenant_id, payload.phone_number)

        if not is_opted_in:
            # For leads from voice calls or email inquiries, consider implied consent
            # (they provided their phone number expecting to be contacted)
            source = lead.extra_data.get("source") if lead.extra_data else None
            if source in ("voice_call", "email"):
                # Auto opt-in with consent type based on source
                consent_method = f"implied_{source}_followup"
                await opt_in_service.opt_in(
                    payload.tenant_id,
                    payload.phone_number,
                    method=consent_method
                )
                logger.info(f"Auto opted-in {payload.phone_number} for {source} follow-up")
            else:
                logger.info(f"Phone {payload.phone_number} not opted in, skipping follow-up")
                return {"status": "skipped", "reason": "not_opted_in"}

        # Atomically CLAIM this follow-up with a short-lived lease before
        # composing/sending. Mirrors the drip atomic-claim pattern (commit
        # 524031f): Cloud Tasks retries on any non-2xx (timeout, worker error),
        # and the LLM/send path below takes hundreds of ms — long enough for a
        # retry to pass the line 62 already_sent check and double-send.
        #
        # The claim writes a LEASE marker (followup_in_progress_at), NOT
        # followup_sent_at. followup_sent_at — the durable "sent, never resend"
        # marker every other path checks — is only set AFTER the SMS actually
        # goes out (see _mark_followup_sent below). Setting it up front was the
        # old "claim-before-work" bug: a send/store failure orphaned the lead as
        # sent-but-empty with no possible recovery, because the retry was blocked
        # by the lead's own claim.
        #
        # The UPDATE matches only if followup_sent_at is unset AND no live lease
        # is held (none, or one older than FOLLOWUP_LEASE_TTL). rowcount==0 means
        # another worker holds a fresh claim or it's already sent → skip. Lease
        # timestamps are canonical UTC ISO strings, so the lexicographic `<`
        # comparison against the cutoff is a correct chronological comparison.
        # extra_data is JSON (not JSONB) so we cast. updated_at is TIMESTAMP
        # WITHOUT TIME ZONE (naive) — compute it in SQL as naive UTC; binding an
        # aware datetime.now(timezone.utc) makes asyncpg raise "can't subtract
        # offset-naive and offset-aware datetimes".
        now_iso = datetime.now(timezone.utc).isoformat()
        lease_cutoff_iso = (datetime.now(timezone.utc) - FOLLOWUP_LEASE_TTL).isoformat()
        claim_result = await db.execute(
            text(
                """
                UPDATE leads
                SET extra_data = jsonb_set(
                        COALESCE(extra_data::jsonb, '{}'::jsonb),
                        '{followup_in_progress_at}',
                        to_jsonb(CAST(:now_iso AS text))
                    )::json,
                    updated_at = (now() AT TIME ZONE 'utc')
                WHERE id = :lead_id
                  AND tenant_id = :tenant_id
                  AND (extra_data::jsonb ->> 'followup_sent_at') IS NULL
                  AND (
                        (extra_data::jsonb ->> 'followup_in_progress_at') IS NULL
                        OR (extra_data::jsonb ->> 'followup_in_progress_at') < :lease_cutoff_iso
                      )
                """
            ),
            {
                "lead_id": payload.lead_id,
                "tenant_id": payload.tenant_id,
                "now_iso": now_iso,
                "lease_cutoff_iso": lease_cutoff_iso,
            },
        )
        await db.commit()
        if claim_result.rowcount == 0:
            logger.warning(
                f"Follow-up for lead {payload.lead_id} already sent or claimed by "
                f"another worker, skipping send"
            )
            return {"status": "skipped", "reason": "already_claimed"}
        await db.refresh(lead)

        # Create new conversation for follow-up
        conversation_service = ConversationService(db)
        conversation = await conversation_service.create_conversation(
            tenant_id=payload.tenant_id,
            channel="sms",
            external_id=f"followup-{payload.lead_id}",
        )

        # Update conversation with phone number
        from app.persistence.repositories.conversation_repository import ConversationRepository
        conv_repo = ConversationRepository(db)
        conv = await conv_repo.get_by_id(payload.tenant_id, conversation.id)
        if conv:
            conv.phone_number = payload.phone_number
            await db.commit()

        # The atomic claim above set the in-progress lease; here we only link the
        # new conversation. followup_sent_at is set later, after the send actually
        # succeeds. (New dict to trigger SQLAlchemy change detection.)
        extra_data = dict(lead.extra_data or {})
        extra_data["followup_conversation_id"] = conversation.id
        lead.extra_data = extra_data
        lead.conversation_id = conversation.id  # Update primary conversation link
        await db.commit()

        # Compose the initial message. A template the tenant configured (Settings →
        # SMS → Auto-Reply Templates, or the global follow-up message) always wins;
        # the LLM only composes when nothing is configured for this lead. The order
        # used to be reversed — LLM first, templates only if the LLM call raised —
        # and since the composer swallows its own errors, the template branch was
        # unreachable and tenants' templates were silently ignored.
        initial_message = _configured_initial_message(lead, sms_config)
        if initial_message is None:
            followup_msg_service = FollowUpMessageService(db)
            try:
                initial_message = await followup_msg_service.compose_followup_message(
                    tenant_id=payload.tenant_id,
                    lead=lead,
                )
                logger.info(f"LLM-generated follow-up message for lead {payload.lead_id}")
            except Exception as e:
                logger.warning(
                    f"LLM follow-up failed for lead {payload.lead_id}, using default: {e}"
                )
                initial_message = _default_initial_message(lead)

        # Build status callback URL based on provider
        status_callback_url = None
        if settings.api_base_url:
            webhook_prefix = factory.get_webhook_path_prefix(sms_config)
            status_callback_url = f"{settings.api_base_url}/api/v1/sms{webhook_prefix}/status"

        # Send SMS via the configured provider. The failure handling below is built
        # around one rule: NEVER double-text a customer. It splits failures by what
        # we can prove about delivery:
        #   • opted-out / Telnyx error response / connection never established →
        #     message was NOT delivered → safe to release the lease and let Cloud
        #     Tasks retry a real send (single send).
        #   • ambiguous failure (timeout / connection drop) → Telnyx may have already
        #     sent it → do NOT retry; mark sent and flag for manual verification.
        try:
            send_result = await sms_provider.send_sms(
                to=payload.phone_number,
                from_=from_phone,
                body=initial_message,
                status_callback=status_callback_url,
            )
        except RecipientOptedOutError:
            # Carrier-level opt-out we never saw an inbound STOP for. Definitely not
            # delivered. Sync state and skip (no retry — Telnyx rejects every send).
            from app.domain.services.opt_out_reconciler import (
                reconcile_carrier_opt_out,
            )
            logger.info(
                f"Follow-up: recipient {payload.phone_number} opted out at "
                f"carrier — syncing opt-out, skipping send"
            )
            await reconcile_carrier_opt_out(
                db, payload.tenant_id, payload.phone_number,
                method="telnyx_blocked", reason="opted_out_telnyx",
            )
            await _release_followup_lease(db, payload.tenant_id, payload.lead_id)
            return {"status": "skipped", "reason": "opted_out"}
        except UNDELIVERED_SEND_ERRORS as send_err:
            # Telnyx returned an error response (4xx/5xx — the Messages API only
            # queues on 2xx; 5xx was already retried 3x inside the provider), or the
            # connection was never established (DNS/TCP/TLS/pool). Either way the
            # message provably did NOT go out, so release the lease and re-send —
            # it cannot double-text. The re-attempt is a fresh task we schedule
            # ourselves (like the quiet-hours deferral) rather than a Cloud Tasks
            # retry of this one: followup_scheduled=True blocks any automatic
            # reschedule, so a provider outage longer than the queue's retry budget
            # would otherwise strand the follow-up for good. Only if that
            # scheduling fails do we fall back to re-raising for a queue retry.
            logger.warning(
                f"Follow-up send to {payload.phone_number} (lead {payload.lead_id}) "
                f"not delivered ({describe_send_error(send_err)}); releasing lease "
                f"and retrying in {UNDELIVERED_SEND_RETRY_SECONDS}s"
            )
            await _release_followup_lease(db, payload.tenant_id, payload.lead_id)
            retry_task = await _schedule_followup_task(payload, UNDELIVERED_SEND_RETRY_SECONDS)
            if retry_task:
                return {
                    "status": "deferred",
                    "reason": "send_rejected",
                    "deferred_seconds": UNDELIVERED_SEND_RETRY_SECONDS,
                }
            raise
        except Exception:
            # Ambiguous failure (timeout, connection reset, unexpected error): Telnyx
            # may have received and sent the message even though we got no response.
            # To guarantee we never send a duplicate, we do NOT retry the send. Mark
            # it sent (blocks any resend) and flag for manual delivery verification.
            logger.error(
                f"Follow-up send to {payload.phone_number} (lead {payload.lead_id}) "
                f"failed with an ambiguous error; treating as possibly-sent to avoid a "
                f"duplicate text. Verify delivery manually.",
                exc_info=True,
            )
            try:
                await _mark_followup_sent(db, payload.tenant_id, payload.lead_id)
            except Exception as mark_err:
                logger.error(
                    f"Also failed to mark lead {payload.lead_id} sent after an "
                    f"ambiguous send error: {mark_err}",
                    exc_info=True,
                )
            return {"status": "uncertain", "reason": "send_ambiguous_marked_sent"}

        # Telnyx accepted the message. Mark followup_sent_at NOW — the durable "done,
        # never resend" marker every other path checks — and do it best-effort: a
        # transient DB error here must NOT bubble into a 500, because a Cloud Tasks
        # retry of an already-sent message could double-text. If it fails, the lease
        # still expires via TTL and nothing auto-reschedules (followup_scheduled is
        # set), so the customer is not re-contacted.
        try:
            await _mark_followup_sent(db, payload.tenant_id, payload.lead_id)
        except Exception as mark_err:
            logger.error(
                f"Follow-up SMS sent for lead {payload.lead_id} but failed to mark "
                f"followup_sent_at: {mark_err}",
                exc_info=True,
            )

        # Store the outbound message — BEST-EFFORT. The customer already received
        # the SMS, so a storage failure must not fail the task or trigger a resend;
        # just log it so the gap is visible. (The lead will still show no assistant
        # message, but it will not be re-contacted.)
        try:
            await conversation_service.add_message(
                payload.tenant_id,
                conversation.id,
                "assistant",
                initial_message,
            )
        except Exception as store_err:
            logger.error(
                f"Follow-up SMS sent for lead {payload.lead_id} but failed to store "
                f"the outbound message in conversation {conversation.id}: {store_err}",
                exc_info=True,
            )

        logger.info(
            f"Follow-up SMS sent: lead_id={payload.lead_id}, "
            f"conversation_id={conversation.id}, message_id={send_result.message_id}, "
            f"provider={send_result.provider}"
        )

        return {
            "status": "success",
            "conversation_id": conversation.id,
            "message_id": send_result.message_id,
            "provider": send_result.provider,
        }

    except Exception as e:
        logger.error(f"Error processing follow-up task: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Follow-up processing failed: {str(e)}",
        )


async def _mark_followup_sent(db: AsyncSession, tenant_id: int, lead_id: int) -> None:
    """Stamp followup_sent_at (UTC ISO) and clear the in-progress lease.

    Called only after the SMS has actually been sent. followup_sent_at is the
    durable marker every other path checks to avoid double-contacting a lead, so
    it must not be set until the send succeeds. Raw SQL with a naive-UTC
    updated_at (asyncpg rejects aware datetimes against the naive column); the
    `- 'followup_in_progress_at'` drops the lease key now that it's no longer needed.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    await db.execute(
        text(
            """
            UPDATE leads
            SET extra_data = (
                    jsonb_set(
                        COALESCE(extra_data::jsonb, '{}'::jsonb),
                        '{followup_sent_at}',
                        to_jsonb(CAST(:now_iso AS text))
                    ) - 'followup_in_progress_at'
                )::json,
                updated_at = (now() AT TIME ZONE 'utc')
            WHERE id = :lead_id AND tenant_id = :tenant_id
            """
        ),
        {"lead_id": lead_id, "tenant_id": tenant_id, "now_iso": now_iso},
    )
    await db.commit()


async def _release_followup_lease(db: AsyncSession, tenant_id: int, lead_id: int) -> None:
    """Clear the in-progress lease so a Cloud Tasks retry can re-claim this lead.

    Used when the send fails or is skipped before followup_sent_at is set.
    Best-effort: if this itself fails, the lease just expires via FOLLOWUP_LEASE_TTL
    instead. Never raises, so it can't mask the original send error in the caller.
    """
    try:
        await db.execute(
            text(
                """
                UPDATE leads
                SET extra_data = (
                        COALESCE(extra_data::jsonb, '{}'::jsonb)
                        - 'followup_in_progress_at'
                    )::json,
                    updated_at = (now() AT TIME ZONE 'utc')
                WHERE id = :lead_id AND tenant_id = :tenant_id
                """
            ),
            {"lead_id": lead_id, "tenant_id": tenant_id},
        )
        await db.commit()
    except Exception as e:
        logger.warning(
            f"Failed to release follow-up lease for lead {lead_id}: {e} "
            f"(lease will expire via TTL)"
        )


def _configured_initial_message(lead: Lead, sms_config: TenantSmsConfig) -> str | None:
    """The tenant-configured follow-up message for this lead, or None if none applies.

    Precedence: subject-phrase template → ``__{source}_default`` template → global
    ``followup_initial_message``. Placeholders ``{name}`` / ``{first_name}`` are
    filled from the lead.
    """
    sms_settings = sms_config.settings if isinstance(sms_config.settings, dict) else {}

    template_key, template_data = resolve_followup_template(sms_settings, lead.extra_data)
    template = template_message(template_data)
    if template:
        logger.info(f"Using configured follow-up template '{template_key}' for lead {lead.id}")
        return render_followup_message(template, lead.name)

    global_template = sms_settings.get("followup_initial_message")
    if isinstance(global_template, str) and global_template.strip():
        logger.info(f"Using global follow-up template for lead {lead.id}")
        return render_followup_message(global_template, lead.name)

    return None


def _default_initial_message(lead: Lead) -> str:
    """Last-resort message when nothing is configured and the LLM composer fails."""
    lead_name = lead.name or ""
    first_name = lead_name.split()[0] if lead_name else ""
    source = lead.extra_data.get("source") if lead.extra_data else None

    if source == "voice_call":
        if first_name:
            return f"Hi {first_name}! Thanks for calling earlier. I wanted to follow up and see if I can help with any other questions. What brings you to us today?"
        return "Hi! Thanks for calling earlier. I wanted to follow up and see if I can help with any other questions. What brings you to us today?"
    elif source == "email":
        if first_name:
            return f"Hi {first_name}! We saw your 'get in touch' form. Can I help answer any questions?"
        return "Hi! We saw your 'get in touch' form. Can I help answer any questions?"
    else:
        if first_name:
            return f"Hi {first_name}! Thanks for reaching out. I wanted to follow up and see how I can help you today."
        return "Hi! Thanks for reaching out. I wanted to follow up and see how I can help you today."


def _is_quiet_hours(tz_name: str) -> bool:
    """Check if current time is within quiet hours (9 PM - 8 AM) in the given timezone."""
    try:
        tz = ZoneInfo(tz_name)
    except (KeyError, ValueError):
        tz = ZoneInfo("UTC")
    now_local = datetime.now(timezone.utc).astimezone(tz).time()
    # Quiet hours span midnight: 21:00 -> 08:00
    return now_local >= QUIET_HOURS_START or now_local < QUIET_HOURS_END


def _seconds_until_quiet_hours_end(tz_name: str) -> int:
    """Calculate seconds from now until quiet hours end (8 AM) in the given timezone."""
    try:
        tz = ZoneInfo(tz_name)
    except (KeyError, ValueError):
        tz = ZoneInfo("UTC")
    now = datetime.now(timezone.utc).astimezone(tz)
    # Target is 8 AM today or tomorrow
    target = now.replace(hour=QUIET_HOURS_END.hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return int((target - now).total_seconds())


async def _check_quiet_hours_and_defer(
    sms_config: TenantSmsConfig,
    payload: FollowUpTaskPayload,
) -> dict[str, Any] | None:
    """If it's quiet hours, reschedule the follow-up and return a response dict.

    Returns None if not in quiet hours (caller should proceed normally).
    """
    tz_name = sms_config.timezone or "UTC"
    if not _is_quiet_hours(tz_name):
        return None

    delay_seconds = _seconds_until_quiet_hours_end(tz_name)
    logger.info(
        f"Quiet hours active for tenant {payload.tenant_id} (tz={tz_name}). "
        f"Deferring follow-up for lead {payload.lead_id} by {delay_seconds}s"
    )

    task_url = _followup_task_url()
    if not task_url:
        logger.error("Cannot defer follow-up: cloud_tasks_worker_url not configured")
        return {"status": "skipped", "reason": "cannot_defer_no_worker_url"}

    # Reschedule via Cloud Tasks (a failure here propagates → the task is retried)
    from app.infrastructure.cloud_tasks import CloudTasksClient

    await CloudTasksClient().create_task_async(
        payload=_followup_task_payload(payload),
        url=task_url,
        delay_seconds=delay_seconds,
    )

    return {
        "status": "deferred",
        "reason": "quiet_hours",
        "deferred_seconds": delay_seconds,
    }


def _followup_task_url() -> str | None:
    """The /followup worker URL derived from the configured Cloud Tasks worker URL."""
    worker_base_url = settings.cloud_tasks_worker_url
    if not worker_base_url:
        return None
    if worker_base_url.endswith("/process-sms"):
        worker_base_url = worker_base_url[:-12]
    return f"{worker_base_url.rstrip('/')}/followup"


def _followup_task_payload(payload: FollowUpTaskPayload) -> dict[str, Any]:
    return {
        "tenant_id": payload.tenant_id,
        "lead_id": payload.lead_id,
        "phone_number": payload.phone_number,
    }


async def _schedule_followup_task(payload: FollowUpTaskPayload, delay_seconds: int) -> str | None:
    """Schedule a fresh /followup task for this lead. Returns the task name, or None
    if it could not be scheduled (caller decides how to fall back)."""
    task_url = _followup_task_url()
    if not task_url:
        logger.error("Cannot schedule follow-up retry: cloud_tasks_worker_url not configured")
        return None
    from app.infrastructure.cloud_tasks import CloudTasksClient

    try:
        return await CloudTasksClient().create_task_async(
            payload=_followup_task_payload(payload),
            url=task_url,
            delay_seconds=delay_seconds,
        )
    except Exception as e:
        logger.error(f"Failed to schedule follow-up retry for lead {payload.lead_id}: {e}")
        return None

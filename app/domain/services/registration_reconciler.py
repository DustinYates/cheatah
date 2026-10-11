"""Promote leads to the "registered" pipeline stage when they become customers.

Jackrabbit families sync into the `customers` table (Zapier family-sync,
customer-update, and the customer-lookup cache), but nothing linked that back to
the lead who originally inquired. Staff had to drag each lead to Registered by
hand, and until they did, the lead stayed in drip campaigns that keep nudging an
already-registered family to sign up.

This module gives every place that observes an active customer one idempotent,
exception-safe entry point to bring the pipeline back in sync. It runs in its
own session so a failure here can never poison the caller's session (some
callers are mid-conversation and keep using their ORM objects afterwards).
"""

import logging
from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phone import normalize_phone_e164
from app.persistence.models.customer import Customer
from app.persistence.models.lead import Lead
from app.persistence.models.tenant_pipeline_stage import TenantPipelineStage

logger = logging.getLogger(__name__)

REGISTERED_STAGE = "registered"
DRIP_CANCEL_REASON = "registered"

# Stages that sit AFTER Registered on a board but still mean "not a customer".
# A family that registers has clearly left them.
_REOPENABLE_STAGES = frozenset({"lost_opportunity"})


def is_promotable(stage: str | None, positions: dict[str, int]) -> bool:
    """True if a lead in `stage` should move forward to Registered.

    Forward-only: stages at or past Registered (e.g. Enrolled) are left alone,
    as are unknown custom stages we can't place on the board.
    """
    if stage is None:
        return True
    if stage == REGISTERED_STAGE:
        return False
    if stage in _REOPENABLE_STAGES:
        return True
    if stage not in positions:
        return False
    return positions[stage] < positions[REGISTERED_STAGE]


def usable_phone(phone: str | None) -> str | None:
    """E.164 phone, or None if it can't be normalized (e.g. the literal "None")."""
    normalized = normalize_phone_e164(phone) if phone else None
    return normalized if normalized and normalized.startswith("+") else None


def _clean_email(email: str | None) -> str | None:
    return (email or "").strip() or None


def _default_session_factory() -> Callable[[], AsyncSession]:
    from app.persistence.database import AsyncSessionLocal

    return AsyncSessionLocal


async def _stage_positions(session: AsyncSession, tenant_id: int) -> dict[str, int]:
    """Tenant's stage key -> board position (defaults if never customized)."""
    result = await session.execute(
        select(TenantPipelineStage.key, TenantPipelineStage.position).where(
            TenantPipelineStage.tenant_id == tenant_id
        )
    )
    positions = {key: pos for key, pos in result.all()}
    if positions:
        return positions

    # Lazy import: the defaults live with the stages API.
    from app.api.routes.pipeline_stages import DEFAULT_PIPELINE_STAGES

    return {s["key"]: s["position"] for s in DEFAULT_PIPELINE_STAGES}


async def promote_matching_leads(
    session: AsyncSession,
    tenant_id: int,
    phone: str | None,
    email: str | None,
    *,
    customer_id: int | None = None,
    dry_run: bool = False,
) -> list[tuple[int, str | None]]:
    """Move leads matching phone/email to Registered and cancel their drips.

    Returns (lead_id, previous_stage) for each lead promoted (or that would be,
    when dry_run). Raises on DB errors — callers own error handling.
    """
    positions = await _stage_positions(session, tenant_id)
    if REGISTERED_STAGE not in positions:
        return []

    # Lazy imports avoid an import cycle (lead/drip services -> this module).
    from app.domain.services.drip_campaign_service import DripCampaignService
    from app.persistence.repositories.lead_repository import LeadRepository

    leads = await LeadRepository(session).find_by_email_or_phone(
        tenant_id, email=_clean_email(email), phone=usable_phone(phone)
    )
    to_promote = [
        (lead.id, lead.pipeline_stage)
        for lead in leads
        if is_promotable(lead.pipeline_stage, positions)
    ]
    if not to_promote or dry_run:
        return to_promote

    await session.execute(
        update(Lead)
        .where(Lead.tenant_id == tenant_id, Lead.id.in_([lead_id for lead_id, _ in to_promote]))
        # Listing updated_at in SET suppresses its onupdate, so an automated
        # stage move doesn't reshuffle the Contacts page sort order.
        .values(pipeline_stage=REGISTERED_STAGE, updated_at=Lead.updated_at)
        .execution_options(synchronize_session=False)
    )
    await session.commit()

    drip_service = DripCampaignService(session)
    for lead_id, old_stage in to_promote:
        await drip_service.cancel_all_for_lead(tenant_id, lead_id, DRIP_CANCEL_REASON)
        logger.info(
            f"[REGISTRATION-SYNC] Lead {lead_id} {old_stage} -> {REGISTERED_STAGE} "
            f"(customer {customer_id}, tenant {tenant_id})"
        )
    return to_promote


async def reconcile_registered_customer(
    customer: Customer | None,
    *,
    session_factory: Callable[[], AsyncSession] | None = None,
) -> int:
    """Promote every lead matching an active customer. Never raises.

    Idempotent: safe to call on every sync. Returns the number of leads promoted.
    """
    if customer is None or customer.status != "active":
        return 0

    tenant_id = customer.tenant_id
    customer_id = customer.id
    try:
        async with (session_factory or _default_session_factory())() as session:
            promoted = await promote_matching_leads(
                session, tenant_id, customer.phone, customer.email, customer_id=customer_id
            )
        return len(promoted)
    except Exception as e:
        logger.error(
            f"[REGISTRATION-SYNC] Failed for customer {customer_id} tenant {tenant_id}: {e}",
            exc_info=True,
        )
        return 0


async def reconcile_new_lead(
    tenant_id: int,
    phone: str | None,
    email: str | None,
    *,
    session_factory: Callable[[], AsyncSession] | None = None,
) -> int:
    """Promote a just-captured lead if it already belongs to an active customer.

    Never raises. Returns the number of leads promoted.
    """
    phone, email = usable_phone(phone), _clean_email(email)
    if not phone and not email:
        return 0
    try:
        from app.persistence.repositories.customer_repository import CustomerRepository

        async with (session_factory or _default_session_factory())() as session:
            customer = await CustomerRepository(session).find_active_by_phone_or_email(
                tenant_id, phone=phone, email=email
            )
            if customer is None:
                return 0
            promoted = await promote_matching_leads(
                session, tenant_id, customer.phone, customer.email, customer_id=customer.id
            )
        return len(promoted)
    except Exception as e:
        logger.error(
            f"[REGISTRATION-SYNC] New-lead check failed tenant {tenant_id}: {e}",
            exc_info=True,
        )
        return 0

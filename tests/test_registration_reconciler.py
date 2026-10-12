"""Unit tests for promoting leads to Registered when they become customers.

Covers the pure stage rule (is_promotable), promote_matching_leads, and the
exception-safe entry points. All DB access is mocked, so these tests never touch
the real database.
"""

import types
from contextlib import asynccontextmanager

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.domain.services import registration_reconciler as rr

# Tenant 3's real board: Lost Opportunity sits AFTER Registered.
T3_POSITIONS = {
    "new_lead": 0, "contacted": 1, "2nd_contact": 2, "3rd_contact": 3,
    "interested": 4, "registered": 5, "lost_opportunity": 6,
}
DEFAULT_POSITIONS = {
    "new_lead": 0, "contacted": 1, "interested": 2, "registered": 3, "enrolled": 4,
}


# ── Pure stage rule ──────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "stage,positions,expected",
    [
        ("new_lead", T3_POSITIONS, True),
        ("3rd_contact", T3_POSITIONS, True),
        ("interested", T3_POSITIONS, True),
        (None, T3_POSITIONS, True),                       # never staged
        ("lost_opportunity", T3_POSITIONS, True),         # registering reopens a lost lead
        ("registered", T3_POSITIONS, False),              # idempotent
        ("enrolled", DEFAULT_POSITIONS, False),           # forward-only: never demote
        ("some_custom_stage", T3_POSITIONS, False),       # unknown → leave alone
    ],
)
def test_is_promotable(stage, positions, expected):
    assert rr.is_promotable(stage, positions) is expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("+12815551234", "+12815551234"),
        ("(281) 555-1234", "+12815551234"),
        ("None", None),        # the literal string seen in tenant 3's customers table
        ("", None),
        (None, None),
    ],
)
def test_usable_phone(raw, expected):
    assert rr.usable_phone(raw) == expected


# ── promote_matching_leads ───────────────────────────────────────────────────

def _lead(lead_id, stage):
    return types.SimpleNamespace(id=lead_id, pipeline_stage=stage)


@pytest.fixture
def patched():
    """Patch stage lookup, lead lookup and the drip service."""
    drip = MagicMock()
    drip.cancel_all_for_lead = AsyncMock(return_value=1)
    lead_repo = MagicMock()
    lead_repo.find_by_email_or_phone = AsyncMock(return_value=[])
    with patch.object(rr, "_stage_positions", AsyncMock(return_value=T3_POSITIONS)) as positions, \
         patch("app.persistence.repositories.lead_repository.LeadRepository",
               return_value=lead_repo), \
         patch("app.domain.services.drip_campaign_service.DripCampaignService",
               return_value=drip):
        yield types.SimpleNamespace(positions=positions, lead_repo=lead_repo, drip=drip)


async def test_promotes_only_eligible_leads_and_cancels_their_drips(patched):
    patched.lead_repo.find_by_email_or_phone.return_value = [
        _lead(1, "new_lead"),
        _lead(2, "registered"),
        _lead(3, "lost_opportunity"),
    ]
    session = AsyncMock()

    promoted = await rr.promote_matching_leads(
        session, 3, "(281) 555-1234", " Mom@Example.com ", customer_id=99
    )

    assert promoted == [(1, "new_lead"), (3, "lost_opportunity")]
    patched.lead_repo.find_by_email_or_phone.assert_awaited_once_with(
        3, email="Mom@Example.com", phone="+12815551234"
    )
    session.execute.assert_awaited_once()
    session.commit.assert_awaited_once()
    assert [c.args for c in patched.drip.cancel_all_for_lead.await_args_list] == [
        (3, 1, "registered"),
        (3, 3, "registered"),
    ]


async def test_dry_run_writes_nothing(patched):
    patched.lead_repo.find_by_email_or_phone.return_value = [_lead(1, "new_lead")]
    session = AsyncMock()

    promoted = await rr.promote_matching_leads(session, 3, "+12815551234", None, dry_run=True)

    assert promoted == [(1, "new_lead")]
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()
    patched.drip.cancel_all_for_lead.assert_not_awaited()


async def test_tenant_without_registered_stage_is_skipped(patched):
    patched.positions.return_value = {"new_lead": 0, "won": 1}
    session = AsyncMock()

    assert await rr.promote_matching_leads(session, 3, "+12815551234", None) == []
    patched.lead_repo.find_by_email_or_phone.assert_not_awaited()


async def test_already_registered_is_a_noop(patched):
    patched.lead_repo.find_by_email_or_phone.return_value = [_lead(2, "registered")]
    session = AsyncMock()

    assert await rr.promote_matching_leads(session, 3, "+12815551234", None) == []
    session.execute.assert_not_awaited()


# ── Exception-safe entry points ──────────────────────────────────────────────

def _factory(session):
    @asynccontextmanager
    async def ctx():
        yield session
    return ctx


def _customer(status="active"):
    return types.SimpleNamespace(
        id=99, tenant_id=3, status=status, phone="+12815551234", email="mom@example.com"
    )


async def test_inactive_customer_is_ignored():
    factory = MagicMock()
    assert await rr.reconcile_registered_customer(_customer("inactive"), session_factory=factory) == 0
    factory.assert_not_called()


async def test_reconcile_registered_customer_counts_promotions():
    with patch.object(rr, "promote_matching_leads",
                      AsyncMock(return_value=[(1, "new_lead"), (3, "interested")])) as promote:
        n = await rr.reconcile_registered_customer(
            _customer(), session_factory=_factory(AsyncMock())
        )
    assert n == 2
    assert promote.await_args.args[1:] == (3, "+12815551234", "mom@example.com")


async def test_reconcile_registered_customer_never_raises():
    with patch.object(rr, "promote_matching_leads", AsyncMock(side_effect=RuntimeError("db down"))):
        assert await rr.reconcile_registered_customer(
            _customer(), session_factory=_factory(AsyncMock())
        ) == 0


async def test_new_lead_without_matching_customer():
    repo = MagicMock()
    repo.find_active_by_phone_or_email = AsyncMock(return_value=None)
    with patch("app.persistence.repositories.customer_repository.CustomerRepository",
               return_value=repo), \
         patch.object(rr, "promote_matching_leads", AsyncMock()) as promote:
        n = await rr.reconcile_new_lead(3, "+12815551234", None, session_factory=_factory(AsyncMock()))
    assert n == 0
    promote.assert_not_awaited()


async def test_new_lead_matching_active_customer_is_promoted():
    repo = MagicMock()
    repo.find_active_by_phone_or_email = AsyncMock(return_value=_customer())
    with patch("app.persistence.repositories.customer_repository.CustomerRepository",
               return_value=repo), \
         patch.object(rr, "promote_matching_leads",
                      AsyncMock(return_value=[(7, "new_lead")])):
        n = await rr.reconcile_new_lead(3, "281-555-1234", None, session_factory=_factory(AsyncMock()))
    assert n == 1
    repo.find_active_by_phone_or_email.assert_awaited_once_with(
        3, phone="+12815551234", email=None
    )


async def test_new_lead_without_contact_info_skips_db():
    factory = MagicMock()
    assert await rr.reconcile_new_lead(3, None, "  ", session_factory=factory) == 0
    factory.assert_not_called()


# ── Manual Kanban move ───────────────────────────────────────────────────────

@pytest.mark.parametrize("stage,expect_cancel", [("registered", True), ("interested", False)])
async def test_manual_stage_move_cancels_drips_only_for_registered(stage, expect_cancel):
    from app.domain.services.lead_service import LeadService

    session = AsyncMock()
    service = LeadService(session)
    service.lead_repo.get_by_id = AsyncMock(return_value=types.SimpleNamespace(
        id=5, pipeline_stage="new_lead", updated_at=None
    ))
    drip = MagicMock()
    drip.cancel_all_for_lead = AsyncMock(return_value=1)
    with patch("app.domain.services.drip_campaign_service.DripCampaignService",
               return_value=drip):
        lead = await service.update_pipeline_stage(3, 5, stage)

    assert lead.pipeline_stage == stage
    if expect_cancel:
        drip.cancel_all_for_lead.assert_awaited_once_with(3, 5, "registered")
    else:
        drip.cancel_all_for_lead.assert_not_awaited()

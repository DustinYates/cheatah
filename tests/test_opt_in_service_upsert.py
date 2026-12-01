"""OptInService writes must be race-safe: one row per (tenant, phone).

Check-then-insert let a drip and a follow-up opting in the same new lead ~50 ms
apart both insert (2026-09-13 and 09-15). Every later lookup for those phones
raised MultipleResultsFound: drip enrollment 985 crashed on each retry, and a
STOP from either phone would have failed to record. Writes are now a single
INSERT ... ON CONFLICT DO UPDATE on uq_sms_opt_ins_tenant_phone.
"""

import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.domain.services.opt_in_service import OptInService
from app.persistence.models.sms_opt_in import SmsOptIn


def _service():
    session = AsyncMock()
    row = MagicMock(spec=SmsOptIn)
    session.execute = AsyncMock(return_value=MagicMock(scalar_one=MagicMock(return_value=row)))
    return OptInService(session), session, row


def _sql(session):
    """The statement as Postgres receives it, and the columns its DO UPDATE sets."""
    stmt = session.execute.call_args.args[0]
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    set_clause = sql.split("DO UPDATE SET", 1)[1].split("RETURNING", 1)[0]
    return sql, set(re.findall(r"(\w+) = ", set_clause))


def test_model_declares_the_unique_index_the_upsert_targets():
    [index] = [i for i in SmsOptIn.__table__.indexes if i.name == "uq_sms_opt_ins_tenant_phone"]
    assert index.unique
    assert [c.name for c in index.columns] == ["tenant_id", "phone_number"]


@pytest.mark.asyncio
async def test_opt_in_is_one_upsert_not_check_then_insert():
    svc, session, row = _service()
    svc.opt_in_repo = MagicMock(get_by_phone=AsyncMock(), create=AsyncMock())

    assert await svc.opt_in(3, "+15550100999", method="implied_email_drip") is row

    svc.opt_in_repo.get_by_phone.assert_not_called()
    svc.opt_in_repo.create.assert_not_called()
    sql, updated = _sql(session)
    assert "ON CONFLICT (tenant_id, phone_number) DO UPDATE" in sql
    assert updated == {"is_opted_in", "opted_in_at", "opt_in_method",
                       "opted_out_at", "opt_out_method", "updated_at"}
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_opt_out_upsert_keeps_the_opt_in_history():
    svc, session, _ = _service()

    await svc.opt_out(3, "+15550100999", method="STOP")

    sql, updated = _sql(session)
    assert "ON CONFLICT (tenant_id, phone_number) DO UPDATE" in sql
    assert updated == {"is_opted_in", "opted_out_at", "opt_out_method", "updated_at"}

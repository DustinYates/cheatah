"""Opt-in service for tracking SMS opt-ins."""

from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.persistence.models.sms_opt_in import SmsOptIn
from app.persistence.repositories.sms_opt_in_repository import SmsOptInRepository


class OptInService:
    """Service for managing SMS opt-ins."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize opt-in service."""
        self.session = session
        self.opt_in_repo = SmsOptInRepository(session)

    async def is_opted_in(self, tenant_id: int, phone_number: str) -> bool:
        """Check if phone number is opted in.
        
        Args:
            tenant_id: Tenant ID
            phone_number: Phone number
            
        Returns:
            True if opted in, False otherwise
        """
        opt_in = await self.opt_in_repo.get_by_phone(tenant_id, phone_number)
        return opt_in.is_opted_in if opt_in else False

    async def opt_in(
        self,
        tenant_id: int,
        phone_number: str,
        method: str = "keyword",
    ) -> SmsOptIn:
        """Opt in a phone number.
        
        Args:
            tenant_id: Tenant ID
            phone_number: Phone number
            method: Opt-in method (keyword, manual, api, etc.)
            
        Returns:
            Opt-in record
        """
        return await self._upsert(
            tenant_id,
            phone_number,
            is_opted_in=True,
            opted_in_at=datetime.utcnow(),
            opt_in_method=method,
            opted_out_at=None,
            opt_out_method=None,
        )

    async def opt_out(
        self,
        tenant_id: int,
        phone_number: str,
        method: str = "STOP",
    ) -> SmsOptIn:
        """Opt out a phone number.
        
        Args:
            tenant_id: Tenant ID
            phone_number: Phone number
            method: Opt-out method (STOP, manual, api, etc.)
            
        Returns:
            Opt-in record (now opted out)
        """
        return await self._upsert(
            tenant_id,
            phone_number,
            is_opted_in=False,
            opted_out_at=datetime.utcnow(),
            opt_out_method=method,
        )

    async def _upsert(self, tenant_id: int, phone_number: str, **status: object) -> SmsOptIn:
        """Write a phone's opt-in status in ONE statement (INSERT ... ON CONFLICT).

        Check-then-insert raced: a drip and a follow-up opting in the same new lead
        50 ms apart both saw no row and both inserted, after which every lookup for
        that phone raised MultipleResultsFound - including a later STOP's opt_out.
        On uq_sms_opt_ins_tenant_phone the second writer updates the first's row.
        Columns not in ``status`` keep their stored values, as the old update did.
        """
        now = datetime.utcnow()
        stmt = (
            pg_insert(SmsOptIn)
            .values(tenant_id=tenant_id, phone_number=phone_number,
                    created_at=now, updated_at=now, **status)
            .on_conflict_do_update(
                index_elements=[SmsOptIn.tenant_id, SmsOptIn.phone_number],
                set_={**status, "updated_at": now},
            )
            .returning(SmsOptIn)
            .execution_options(populate_existing=True)
        )
        opt_in = (await self.session.execute(stmt)).scalar_one()
        await self.session.commit()
        await self.session.refresh(opt_in)
        return opt_in

    async def get_opt_in_status(
        self, tenant_id: int, phone_number: str
    ) -> SmsOptIn | None:
        """Get opt-in status record.
        
        Args:
            tenant_id: Tenant ID
            phone_number: Phone number
            
        Returns:
            Opt-in record or None if not found
        """
        return await self.opt_in_repo.get_by_phone(tenant_id, phone_number)


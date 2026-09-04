#!/usr/bin/env python3
"""Repair drip enrollments that were walked forward without their steps being sent.

Symptom (2026-09-04): a provider rejection on every send (Telnyx account out of
funds → HTTP 403) raised out of advance_step AFTER the step claim had been
committed, so each Cloud Tasks retry advanced to the next step; enrollments ended
"completed" with nothing delivered. The code now hands the step back on an
undelivered send, but rows burned before that fix need resetting.

For each enrollment: current_step := number of assistant messages actually stored
in its `drip-{id}` conversation, status := active, and the next step is scheduled
through the service (same Cloud Task the worker expects). Skips anything whose
state doesn't look burned. Dry-run by default.

    set -a; . ./.env; set +a
    GEMINI_API_KEY=unused uv run python scripts/repair_drip_enrollments.py --tenant 3 880 912 926
    ... --apply            # actually write + schedule
    ... --first-step-delay 10   # minutes before step 1 when nothing was delivered (default 10)
"""
import argparse
import asyncio

from sqlalchemy import select, text

from app.domain.services.drip_campaign_service import DripCampaignService
from app.persistence.database import AsyncSessionLocal
from app.persistence.models.drip_campaign import DripEnrollment


async def main(tenant_id: int, enrollment_ids: list[int], apply: bool, first_step_delay: int) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, false)"), {"t": str(tenant_id)}
        )
        svc = DripCampaignService(session)
        for eid in enrollment_ids:
            enr = (
                await session.execute(
                    select(DripEnrollment).where(
                        DripEnrollment.id == eid, DripEnrollment.tenant_id == tenant_id
                    )
                )
            ).scalar_one_or_none()
            if enr is None:
                print(f"enrollment {eid}: not found for tenant {tenant_id} — SKIP")
                continue
            stored = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM conversations c "
                        "JOIN messages m ON m.conversation_id = c.id "
                        "WHERE c.tenant_id = :t AND c.external_id = :ext AND m.role = 'assistant' "
                        "AND m.content NOT ILIKE 'You''re welcome%'"
                    ),
                    {"t": tenant_id, "ext": f"drip-{eid}"},
                )
            ).scalar_one()
            campaign = await svc.campaign_repo.get_with_steps(tenant_id, enr.campaign_id)
            next_step = next((s for s in campaign.steps if s.step_number == stored + 1), None) if campaign else None
            burned = enr.status == "completed" and stored < enr.current_step and next_step is not None
            delay = first_step_delay if stored == 0 else 0
            plan = (
                f"reset to step {stored}, schedule step {stored + 1} in {delay}m"
                if burned else "SKIP (not a burned enrollment)"
            )
            print(
                f"enrollment {eid}: lead={enr.lead_id} status={enr.status} "
                f"step={enr.current_step} stored={stored} -> {plan}"
            )
            if not burned or not apply:
                continue
            enr.status = "active"
            enr.current_step = stored
            enr.cancelled_reason = None
            task = await svc._schedule_step(enr, delay)
            if not task:
                print(f"  !! scheduling failed for {eid}; leaving unchanged")
                await session.rollback()
                continue
            await session.commit()
            print(f"  scheduled {task.rsplit('/', 1)[-1]} next_step_at={enr.next_step_at}")
    print("APPLIED" if apply else "DRY RUN — nothing written (pass --apply)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenant", type=int, required=True)
    ap.add_argument("enrollment_ids", type=int, nargs="+")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--first-step-delay", type=int, default=10, help="minutes before step 1 when nothing was sent")
    a = ap.parse_args()
    asyncio.run(main(a.tenant, a.enrollment_ids, a.apply, a.first_step_delay))

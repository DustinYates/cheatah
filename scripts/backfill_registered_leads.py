#!/usr/bin/env python3
"""Backfill: move leads that are already active Jackrabbit customers to Registered.

Going forward the registration reconciler does this on every Jackrabbit sync and
new lead; this catches up leads that became customers before it existed. Uses
the same promote_matching_leads() as the live path (forward-only, Lost
Opportunity reopened, phone OR email match, active drips cancelled). Dry-run by
default; prints `lead_id,previous_stage,customer_id` rows so a run can be undone.

    set -a; . ./.env; set +a
    GEMINI_API_KEY=unused uv run python scripts/backfill_registered_leads.py --tenant 3
    ... --apply      # actually write
"""
import argparse
import asyncio
from collections import Counter

from sqlalchemy import select, text

from app.domain.services.registration_reconciler import promote_matching_leads
from app.persistence.database import AsyncSessionLocal
from app.persistence.models.customer import Customer


async def main(tenant_id: int, apply: bool) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, false)"), {"t": str(tenant_id)}
        )
        customers = (
            await session.execute(
                select(Customer.id, Customer.phone, Customer.email)
                .where(Customer.tenant_id == tenant_id, Customer.status == "active")
                .order_by(Customer.id)
            )
        ).all()

        seen: set[int] = set()
        by_stage: Counter[str] = Counter()
        print("lead_id,previous_stage,customer_id")
        for customer_id, phone, email in customers:
            promoted = await promote_matching_leads(
                session, tenant_id, phone, email, customer_id=customer_id, dry_run=not apply
            )
            for lead_id, old_stage in promoted:
                # Shared family emails can match one lead from several customers.
                if lead_id in seen:
                    continue
                seen.add(lead_id)
                by_stage[old_stage or "<none>"] += 1
                print(f"{lead_id},{old_stage},{customer_id}")

    mode = "APPLIED" if apply else "DRY RUN (pass --apply to write)"
    print(f"\n{mode}: {len(seen)} lead(s) from {len(customers)} active customers")
    for stage, n in by_stage.most_common():
        print(f"  {stage}: {n}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenant", type=int, required=True)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.tenant, a.apply))

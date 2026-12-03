# 2026-12-01 — "Dashboard shows SMS, Telnyx shows only calls (last SMS Aug 26)"

## Findings
- [x] Not a bug: since 2026-08-26 inbound SMS is answered by OUR app, not the Telnyx AI
      assistant, so the assistant's Conversations view shows only calls after Aug 26.
      Telnyx MDRs (`/v2/detail_records?filter[record_type]=messaging`) show real traffic
      through today, all `delivered`.
- [x] Telnyx balance hit $0 on the 1st (monthly charges): HTTP 403 code 20012 on every
      send 14:26-21:46 UTC. Dustin topped up (balance $99.89). Same failure as 09-04.
- [x] That outage put inbound replies into a Cloud Tasks retry loop: each attempt re-stored
      the inbound message and a fresh unsent AI reply. Conversation 7529 (tenant 3, ...6138)
      showed 92 messages; the parent received 3. Deleted one of the two stuck tasks (owner
      OK); the other sent ONE reply at 22:23 UTC, Telnyx `delivered`.
- [x] Compliance keywords matched as SUBSTRINGS (`"end" in "weekends"`): parents answering
      "Weekends" were opted out + drip-cancelled, with no reply. 39 app STOP opt-outs since
      08-26; only 6 also appear in Telnyx's carrier opt-out list -> **33 wrongly
      unsubscribed, 27 drips cancelled**. "Yes"/"I'd love to start..." were swallowed by the
      opt-in early return (canned reply never sent).

## Fix (deployed rev `chattercheatah-00883-26v`, /health 200, no startup errors)
- [x] `ComplianceHandler._keyword()`: a keyword counts only as the WHOLE message (lowercased,
      surrounding punctuation/whitespace stripped), the carrier/CTIA rule. DNC phrases still
      catch sentence opt-outs ("stop texting me").
- [x] `SmsService`: opt-in keyword no longer returns early (auto opt-in already ran), so
      "Yes" reaches the AI.
- [x] Tests: 22 new (real misread messages, Telnyx's recorded STOP variants, DNC still
      caught, "Yes"/"START"/"Weekends" reach the reply path). 13 fail on the old code.
      Full suite: same 4 pre-existing failures (promise dedup, send-registration-link).

## Open (needs Dustin / not done)
- [ ] Turn on Telnyx auto-recharge (2nd out-of-funds outage).
- [ ] Review the 33 wrongly opted-out tenant-3 leads before re-subscribing or contacting
      (their reply text was never stored; a couple answered a "don't want to keep
      bothering you" text). Query: app `opt_out_method='STOP'` rows whose number prefix is
      not in `/v2/messaging_optouts` (Telnyx masks the last 4 digits).
- [x] Inbound processing is now idempotent on retry (rev `chattercheatah-00884-6c8`):
      the inbound row is reused by `external_message_id`; the reply is stored only after
      Telnyx accepts it, stamped `provider_message_id` + `in_reply_to`; a retry of an
      answered SMS is a no-op; a failed write after a send logs instead of raising.
      Retries still happen (a later top-up lets the reply out), they just leave no debris.
      Unsent replies (burst-blocked, no provider) are no longer stored either.
      Tests: `tests/test_sms_inbound_retry.py` (5; 4 fail on the old code).
- [x] Conversation 7529 cleaned (owner asked): deleted 87 rows = 43 repeated inbound copies
      (kept the first row per `external_message_id`) + 44 replies Telnyx rejected (403/20012).
      Kept 7: the parent's 4 texts + the 3 replies Cloud Run logs show Telnyx accepting
      (14:22:43, 14:26:00, 22:23:04 UTC; rows 35866/35868/35970). No FKs/triggers on
      `messages`; next seq = max+1 so gaps are harmless. Backup of the 87 full rows:
      `~/convopro_backups/messages_conv_7529_retry_dupes_2026-12-01.json` (opt-in twins
      backup copied there too). Class check: no other conversation has a repeated
      `external_message_id` (every SMS inbound since 09-01 carries one; Aug has 15 without,
      only cluster = conv 6707 "Test" x12 on cutover day 08-26, left alone).
- [x] Drip enrollment 985 (tenant 3): `MultipleResultsFound` in `advance_step`, 23+ retries.
      Cause: duplicate `sms_opt_ins` rows from a check-then-insert race (drip + follow-up
      opting in the same email lead ~50 ms apart; 2 phones, 4 rows, 09-13/09-15, states
      agreed). Owner OK'd the full fix: deleted the newer twin of each (ids 2106, 2114;
      backup JSON in `~/convopro_backups/`), created `uq_sms_opt_ins_tenant_phone` on prod
      by hand (CONCURRENTLY, `indisvalid` true), `OptInService` now upserts (ON CONFLICT),
      idempotent migration `add_sms_opt_ins_unique_phone` for other DBs. Verified the upsert
      against prod's schema in a rolled-back transaction. Deployed rev
      `chattercheatah-00885-npc`. Enrollment 985's retry at 22:50 sent step 2 (Telnyx
      `4031a233...`), now at step 2.
- [ ] Prod `alembic_version` = 'add_sms_templates', a revision not in this repo: find where
      it came from before anyone runs `alembic upgrade` against prod.
- [ ] `tests/conftest.py` `db_session` connects to `.env`'s DATABASE_URL (= prod Supabase):
      tests roll back, but `create_all` can create tables on prod. Point tests at a local DB.

---

# Feature: auto-mark leads "Registered" when they register in Jackrabbit (tenant 3 request, 2026-10-11)

## Problem
The only way a lead reaches the `registered` pipeline stage is a staff member dragging it
on the Kanban. Jackrabbit families already sync into `customers` via Zapier
(`/zapier/family-sync/{tenant_id}`, `/zapier/customer-update`, customer lookup), but
nothing links that back to the lead.
- Tenant 3 today: 217 leads match an ACTIVE Jackrabbit customer by phone but are not
  Registered (194 New Lead, 12 Contacted, 7 Lost Opportunity, 4 Interested).
- 5 of them are in an ACTIVE drip right now → registered families still get
  "ready to sign up?" texts. `advance_step` never checks pipeline stage.

## Design
One service method, called from every place a Jackrabbit family lands:
`LeadService.mark_registered_from_customer(tenant_id, phone, email, jr_status)`
- [x] Skip unless `jr_status` is active or absent (inactive = former customer)
- [x] Skip if tenant has no `registered` stage in `tenant_pipeline_stages`
- [x] Match tenant leads by phone (last 10 digits, via `core/phone.py`) OR email (case-insensitive)
- [x] Only move FORWARD: leads whose stage position < `registered` position
      (Lost Opportunity reopened → Registered, per user)
- [x] Set stage via existing `update_pipeline_stage` semantics (preserve `updated_at`)
- [x] `DripCampaignService.cancel_all_for_lead(..., reason="registered")`
- [x] Idempotent: re-running on an already-registered lead is a no-op

## Hook points
- [x] `zapier_webhooks.py` family-sync (after `upsert_from_jackrabbit`)
- [x] `zapier_webhooks.py` customer-update action=update
- [x] `customer_lookup_service.py:284` (lookup-driven upsert)
- [x] `lead_service.capture_lead` — new lead whose phone/email already matches an active customer

## Backfill
- [x] `scripts/backfill_registered_leads.py --tenant 3` — dry-run by default, `--apply` to write

## Verify
- [x] Unit tests: forward-only, inactive skipped, no-`registered`-stage tenant skipped, drip cancelled, idempotent
- [x] `uv run pytest`
- [x] Dry-run backfill count ≈ 217 on tenant 3


## Review (2026-10-11)
- Reconciler: `app/domain/services/registration_reconciler.py`. Runs in its OWN session so a
  failure can't roll back / expire objects in the caller's session (lookup path is mid-conversation).
- Status: Jackrabbit sends no status for tenant 3 → sync defaults to `active`; reconciler reads
  the normalized `Customer.status`, so "inactive" families are never promoted.
- `UPDATE ... SET updated_at = leads.updated_at` keeps Contacts sort stable (onupdate suppressed).
- Tests: 23 new, all pass. Full suite 395 passed; 4 failures pre-exist on clean tree
  (promise_fulfillment dedup fallback, 3x send_registration_link).
- Dry run tenant 3: 229 leads (202 new_lead, 14 contacted, 8 lost_opportunity, 5 interested);
  13 email-only matches hand-checked — surnames match the Jackrabbit family, 3 are JR phone typos.
- [x] Applied backfill: 229 leads → Registered, 7 drips cancelled (undo file: `tasks/backfill_registered_t3_2026-10-11.csv`).
  Tenant confirmed "has a Jackrabbit account" = registered, so the 171 status-unknown families were included.
- [x] Manual Kanban move to Registered now cancels drips too; cancelled 3 stale drips on already-Registered leads (2811, 2802, 4803).
- [x] Committed on `feat/auto-registered-from-jackrabbit`
- [ ] Deploy — blocked by permission prompt; user to run `gcloud run deploy`
- Out of scope: follow-up SMS still schedules for a registered family's new inquiry (only drips are stopped).

---

# Fix: follow-up worker leaves "sent but empty" orphan leads

## Problem
`app/workers/followup_worker.py` commits `followup_sent_at` BEFORE sending the SMS
and storing the outbound message. If `send_sms()` throws (any non-opt-out error) or
`add_message()` throws, the task 500s → Cloud Tasks retries → retry sees
`followup_sent_at` already set → skips. Result: lead permanently shows "sent" but the
conversation has zero messages (red "needs follow-up" dot, no record of contact).
~16 leads affected since Feb; spike of 8 on 2026-06-01 (tenants 3 + 330).

## Root cause
"Claim-before-work" hazard: the durable done-marker is written before the work that
can fail, and the same marker blocks the retry that should recover it.

## Fix: lease pattern (preserve double-send protection, allow recovery)
- [ ] Add `followup_in_progress_at` lease marker (lives in JSON `extra_data`, no migration)
- [ ] Atomic claim sets the LEASE (not `followup_sent_at`): match only if not already
      sent AND (no lease OR lease older than TTL). rowcount==0 → skip.
- [ ] Set `followup_sent_at` only AFTER `send_sms()` returns successfully (own commit,
      immediately, to shrink the crash window).
- [ ] Wrap `add_message()` in try/except → best-effort. SMS already went out, so a
      store failure must NOT fail the task or trigger a resend; just log it.
- [ ] On `send_sms()` failure (non-opt-out): clear the lease, then re-raise so the
      Cloud Tasks retry can genuinely re-attempt.
- [ ] Keep `RecipientOptedOutError` handling as-is (terminal skip); clear lease too.
- [ ] Keep existing `followup_sent_at` readers intact (leads.py:784, followup_service
      :96/:218, worker line 62) — semantics unchanged: still "done, don't resend".

## Lease TTL
- [ ] Conservative TTL (10 min) so duplicate tasks during a normal sub-second send can't
      double-claim, but a crashed attempt eventually frees for retry.

## Verify
- [ ] `uv run pytest` (follow-up worker tests)
- [ ] Re-read diff: `followup_sent_at` only reachable after a successful send; every
      failure path either clears the lease or is best-effort.
- [ ] No aware/naive datetime regression (SQL computes `updated_at` as naive UTC).

## Out of scope (separate, needs Telnyx delivery logs)
- Backfill/recovery of the ~16 existing orphans — NOT auto-re-triggered here (some may
  already have been texted; only Telnyx logs disambiguate). Handle as a follow-up.

## Review
Done. Root cause confirmed by reading the worker: `followup_sent_at` was committed
by the atomic claim BEFORE send/store, and the same marker blocked the recovery retry.

Code (`app/workers/followup_worker.py`):
- New `FOLLOWUP_LEASE_TTL = 10 min`.
- Claim now writes `followup_in_progress_at` (lease), matching only if not already
  sent AND no live lease. Lexicographic `<` on canonical UTC ISO strings = correct
  chronological compare (verified against real Postgres).
- `_mark_followup_sent()` sets `followup_sent_at` + drops the lease — called only
  after `send_sms()` succeeds, own commit, before anything else that can fail.
- `add_message()` is now best-effort (try/except) — SMS already sent, so a store
  failure must not fail the task or resend.
- Non-opt-out `send_sms()` failure → `_release_followup_lease()` then re-raise, so the
  Cloud Tasks retry can genuinely re-send.
- Existing `followup_sent_at` readers unchanged (semantics still "done, don't resend").

Dupe-text safety (per user requirement "ensure we don't send dupe texts"): send
failures are now classified by what we can prove about delivery —
- `RecipientOptedOutError` → not delivered → release lease + skip.
- `httpx.HTTPStatusError` (Telnyx 4xx/5xx, only queues on 2xx) → not delivered →
  release lease + re-raise so Cloud Tasks retries a real send (no dupe).
- ambiguous (timeout/connection drop = maybe delivered) → do NOT retry; mark sent +
  return "uncertain" + log for manual verification (never double-texts).
Plus: after a successful send the worker never returns non-2xx (mark + store are
best-effort), so a Cloud Tasks retry can't re-send. Concurrent dispatch is serialized
by the atomic lease claim. Net dupe vectors closed: concurrent dispatch, retry-after-
partial-failure, retry-after-ambiguous-send.

Tests (`tests/test_followup_worker.py`, all DB/providers mocked — matches codebase
convention): 5 tests lock in the contract (Telnyx-rejection releases lease + retries;
ambiguous-send marks sent + no retry; store-fail best-effort; happy path marks-then-
stores; lost claim skips). All pass. Raw SQL (jsonb_set / `- key` / lease cutoff)
validated against real Postgres.

Bonus root-cause fix (`tests/conftest.py`): added an autouse fixture that disposes the
global async engine after each test. The suite had a latent event-loop-leak flake —
a pooled asyncpg connection reused across pytest-asyncio per-test loops threw
"Future attached to a different loop" and failed whichever test reused it, purely by
collection order. Adding this test file shifted order and exposed it. Disposing the
pool per test makes the suite order-independent.

Full suite: 4 failed (all pre-existing/unrelated: 3× send_registration_link, 1×
promise_fulfillment dedup — fail identically on baseline), 318 passed (314 + my 4),
4 skipped. Zero regressions.

NOT deployed — needs a Cloud Run deploy to take effect. Backfill of the ~16 existing
orphans deferred (needs Telnyx delivery logs to know who was actually texted).

---

## 2026-09-04 — Tenant 3: "lead responder going off script" + Telnyx 403 outage

### Findings
- [x] Initial follow-up SMS ignores the tenant's Auto-Reply Templates: `followup_worker`
      calls the LLM composer FIRST and only falls back to `_generate_initial_message`
      (the template reader) if the LLM call *raises* — which it never does, because
      `compose_followup_message` swallows its own errors. Templates have only ever
      driven the *delay* (since 3e823fe, 2026-01-06). All 18 recent T3 follow-ups were
      LLM text ("Hi! I'm the automated assistant for…").
- [x] Since 13:00 UTC today every outbound SMS (follow-up + drip) is rejected by Telnyx
      with HTTP 403. Shared Telnyx account balance is **-$0.04 / credit limit $0.00**
      → account-wide, every tenant. Not a code bug; needs funds/auto-recharge.
- [x] Drip cascade on rejected sends: the step CAS is committed BEFORE the send, so a
      send that raises → 500 → Cloud Tasks retry → *next* step. 9 T3 enrollments were
      burned to "completed" today with nothing delivered (880, 912, 926–928, 930–933).
- [x] Provider never logs the Telnyx error body on non-opt-out rejections → 403 was
      undiagnosable from logs.

### Plan
- [x] Follow-up: configured templates first (subject *prefix* match after stripping
      Re:/Fwd:, longest phrase wins → `__{source}_default` → global
      `followup_initial_message`), LLM only when nothing is configured. One shared
      resolver (`followup_templates.py`) used by both the delay lookup and the worker.
- [x] Drip: on an undelivered send (Telnyx error status, or connection never made) hand
      the step back (`_unclaim_step`, status-agnostic, returns bool) and self-schedule a
      fresh advance task in 15 min (`UNDELIVERED_SEND_RETRY_SECONDS`) — not a Cloud Tasks
      retry of the invoking task (a resume_check retry would skip; a long outage would
      exhaust the queue budget). Ambiguous failures (read timeout…) keep the claim and
      continue as "uncertain". Follow-up worker mirrors this (release lease + fresh task).
- [x] Provider: log Telnyx error code/detail on every rejected send;
      `UNDELIVERED_SEND_ERRORS` / `describe_send_error` shared in `telephony/base.py`.
- [x] SMS settings API validates templates (blank message / blank key / delay range) so an
      unusable template can't be saved and then "not used". UI copy now says "starts
      with", states the precedence, and exposes the default (no-template) message.
- [x] Tests: `test_followup_templates.py` (16), `test_followup_worker.py` (+9),
      `test_drip_advance_step.py` (13), `test_followup_service_delay.py` (6). Full suite
      364 passed; the 4 failures are the pre-existing ones (3× send_registration_link,
      1× promise_fulfillment dedup) that fail identically on baseline.
- [x] Adversarial review workflow (4 lenses → 17 findings → 2 verifiers each → critic):
      fixed connection-error misclassification, resume_check/retry-exhaustion stranding,
      status predicate on hand-back, tenant-1 "x" key over-match (→ prefix), hand-back
      failure visibility, missing scheduler tests, repair script, API validation, UI copy.
- [x] Deployed rev `chattercheatah-00878-85c` (commit 20def9d) 15:31 UTC; /health 200, no
      startup errors. Repaired the 9 enrollments (`scripts/repair_drip_enrollments.py`,
      needs `CLOUD_TASKS_WORKER_URL`/`GCP_PROJECT_ID` env + local ADC): all back on their
      true step, status active. Their immediate re-attempts hit the live 403 and took the
      new path — 8× `{'status': 'deferred', 'reason': 'send_rejected', 'seconds': 900}`,
      no cascade, next attempt 15:51 UTC. The provider now logs the real cause:
      **Telnyx HTTP 403 code 20012 "The request cannot be fulfilled because your account
      has been deactivated. It may be out of funds."**

### Not fixable in code (needs Dustin)
- **Telnyx account is deactivated (balance -$0.04, credit limit $0.00; error 20012)** →
  every outbound SMS for every tenant gets HTTP 403 since 13:00 UTC 2026-09-04. Add funds /
  reactivate / enable auto-recharge in the Telnyx portal.
  Pending sends (lead 4936 follow-up, repaired drips) self-retry every 15 min after deploy.
- Tenant 1 has `followup_initial_message = "you rang?"` and a template keyed `"x"` — with
  templates now authoritative, an email lead for ConvoPro with an unmatched subject would
  get "you rang?". Clear/replace it in Settings → SMS.
- Tenant 3's number +12817679141 has voice `connection_id` 2874870294063875315 ("spanish",
  tenant 1's) instead of 2883082129355310357 — calls worked yesterday, but it's drift.
- Tenants 1 and 2 both have dustin.yates143@gmail.com as Gmail → every Gmail push for it
  errors "Multiple rows were found" (`email_webhooks` / `process_gmail_notification`).

### Second report (same tenant, same day): "it used to ask questions, now it answers and stops"
- [x] Who answers SMS: until 2026-08-26 13:01 UTC customers' texts were answered by the
      **Telnyx AI assistant** (003_BSSCypressSpring_NewCustomers; ~90% of replies ended
      with a question) and our app never saw them (number/profile drift). The Aug 26
      re-binding + c0d0da9 routed inbound texts to OUR app (Gemini + tenant 3's direct
      `sms_prompt`); Telnyx assistant SMS transcripts stop that day, our replies end with a
      question only 45-54% of the time. (Same commit also fixed the MultipleResultsFound
      crash that had been forcing follow-ups onto the template path — which is why the
      templates "used to work": 100% template through Aug 24, 100% LLM from Aug 31.)
- [x] Cause 1 (dominant): `SmsService._format_sms_response` cut every reply to the first
      sentence group ≤160 chars and dropped the rest — usually the trailing question.
      Live-model eval on 12 real customer turns: raw replies ended with "?" 10/12 but
      averaged 196 chars, so the question was being chopped before send. Now capped at
      `MAX_SMS_LENGTH_LONG` (1600, carrier-concatenated) at a sentence boundary.
- [x] Cause 2: no "keep the conversation flowing" rule on any SMS prompt path (chat has
      one; the Telnyx assistant says "ask one question at a time"). Added
      `PromptService._sms_conversation_instructions()` to v1, v2-direct and v2-assembled
      SMS prompts. Eval after: 10/12 end with "?", avg 143 chars (max 215); the two
      exceptions are the intended "not interested" close and a mid-message question.
- [x] Tests: `test_prompt_service_sms_flow.py` (5), `test_sms_service.py` formatter test
      rewritten to the new contract.
- [x] Deployed rev `chattercheatah-00879-rfm` (commit f33e581); /health 200. Post-deploy check of
      reply lengths / question rate is only possible once Telnyx has funds (sends 403 today).

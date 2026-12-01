# Lessons

Patterns captured after corrections, to avoid repeating mistakes.

---

## Aware datetimes crash Core/raw-SQL writes to naive timestamp columns (2026-05-22)

**Mistake:** Two "duplicate prevention" atomic-claim fixes (drip `524031f`, follow-up
`b4100af`) wrote `datetime.now(timezone.utc)` (timezone-**aware**) to `updated_at`,
which is `TIMESTAMP WITHOUT TIME ZONE` (naive). asyncpg's `timestamp_encode` then
raises `can't subtract offset-naive and offset-aware datetimes`, 500-ing the worker on
its first DB write. Result: **drip dead ~7 days, email follow-up dead ~4 days, in prod.**
I shipped the same bug twice and didn't catch it until the tenant reported silence.

**Why it slipped through:** ORM attribute assignment (`obj.updated_at = aware_dt`) had
always *looked* fine because the model column has `onupdate=datetime.utcnow` (naive),
which overrides the aware value on flush. So aware datetimes "work" everywhere via the
ORM — but ONLY because `onupdate=datetime.utcnow` (naive) fires when the column is NOT
explicitly set. The crash appears whenever the aware value reaches the column: a Core
`update().values(...)`, a raw `text()` UPDATE, **or an explicit ORM assignment**
(`obj.updated_at = datetime.now(timezone.utc)`, which bypasses `onupdate`). Columns with
**no `onupdate`** (e.g. `drip_enrollments.next_step_at`) crash unconditionally.

**This bit twice in one session:** my first fix patched only the `.values()` CAS and
missed the ORM `enrollment.updated_at = ...` / `next_step_at = ...` assignments — so the
drip then fired a lead's entire 4-step sequence in 15s (post-CAS crash → Cloud Tasks
retry → each retry advanced+sent a step).

**Rules:**
1. Use naive UTC for **every** datetime written to a naive column, regardless of path
   (Core `.values()`, raw SQL, OR ORM attribute assignment): `datetime.now(timezone.utc).replace(tzinfo=None)`
   in Python, `(now() AT TIME ZONE 'utc')` in SQL. A `_naive_utcnow()` helper keeps it DRY.
2. This codebase stores **naive UTC** in all `*_at` DateTime columns (CLAUDE.md). Do NOT
   assume the ORM saves you — `onupdate` only fires when the column isn't explicitly set.
3. When fixing, grep for **all** writes to the column (`= datetime.now(timezone.utc)`
   assignments too), not just `.values(`. The bug you're copying may be the bug.
4. **Cascade trap:** an atomic CAS that commits the advance *separately, before* a later
   commit that crashes turns one crash into a runaway — each Cloud Tasks retry advances.
5. **Verify a worker DB-write hotfix end-to-end before declaring done** — trigger the
   endpoint with a throwaway 555-number lead and confirm the DB state, not just "no error".

**Recovery note:** background-worker tasks retry via Cloud Tasks (`maxAttempts: 100`,
`maxBackoff: 3600s`), so a crashing worker silently piles up a backlog that **blasts all
at once** when the bug is fixed. Before deploying a fix for a long-broken worker, decide
what to do with the queued backlog (`sms-processing` is shared across all tenants).
Purging it is a human-in-the-loop action (the safety layer blocks agent-initiated mass
deletion of shared jobs — by design).

---

## Carrier-level (Telnyx) opt-outs never reach our opt-out logic (2026-06-02)

**Symptom (tenant 3):** A lead's timeline showed a bot "You have successfully been
unsubscribed... Reply START to re-subscribe" message, but the customer was NOT on the
do-not-contact list, NOT marked opted-out, and STILL ACTIVE in a drip campaign.

**Root cause:** Telnyx handles STOP/unsubscribe at the messaging-profile level for 10DLC
compliance. It sends the confirmation and suppresses the number ITSELF, and never delivers
an inbound `message.received` STOP webhook to us. Our only opt-out sync path was
`compliance_handler` on inbound SMS — which never ran. We only learned of the confirmation
later when the `ai-call-complete` insight fetch blindly stored it (source
`telnyx_ai_assistant`) with no opt-out detection. So our opt-in / DNC / drip state stayed
stale while Telnyx silently blocked every further send.

**Tell-tale diagnostic:** the stored message's wording/`source` proves origin.
- Our code: "You have been unsubscribed... Reply START to opt back in." (compliance_handler)
- Telnyx carrier: "You have **successfully** been unsubscribed... from **this number**.
  Reply START to **re-subscribe**." with `metadata.source = "telnyx_ai_assistant"`.
If the text/source is Telnyx's, OUR code did not send it — look outside the app.

**Rules:**
1. An opt-out can happen at THREE layers — app (our STOP handler), Telnyx (messaging
   profile auto-STOP), and carrier (spam-report → STOP). Only the first writes our DB.
   Always reconcile the other two back into `sms_opt_ins` + drip state.
2. The durable signal for a carrier opt-out is the OUTBOUND send getting rejected
   (Telnyx error code **40300** "Destination banned"). Telnyx may reject synchronously OR
   accept-then-fail via `message.failed`. Handle BOTH.
3. Drip/followup send paths must catch `RecipientOptedOutError` and sync — never just let
   it bubble (Cloud Tasks would retry a send Telnyx will always reject, leaving the
   enrollment ACTIVE forever).
4. When you find a desync bug, sweep ALL tenants for the same pattern before declaring
   done — tenant 3's report was 1 of 4 affected leads (2 in t3, 2 in t330).

**Fix:** `app/domain/services/opt_out_reconciler.py` (idempotent `reconcile_carrier_opt_out`)
called from 3 detection points: ingested confirmation text (`ai-call-complete`), blocked
send (`RecipientOptedOutError` in drip + followup), and `message.failed` 40300 webhook.

---

## Configured templates were unreachable behind an LLM-first branch (2026-09-04)

**Symptom (tenant 3):** "Lead responder going off script — it isn't using my auto-reply
templates." Every initial follow-up SMS was LLM text ("Hi! I'm the automated assistant
for…") even though six subject templates were configured in Settings → SMS.

**Root cause:** `followup_worker` did `try: LLM compose … except: use templates`. The
composer swallows its own errors, so the `except` never ran and the template branch was
dead code from the day the LLM path was added (3e823fe). Templates only ever set the
*delay*. Nothing failed, no log said "template ignored" — it just quietly did the wrong thing.

**Rules:**
1. Configuration the UI lets a tenant set MUST be the first thing consulted. An LLM (or
   any "smart" default) is the fallback for *no config*, never the primary path with
   config as the fallback.
2. "Fallback on exception" ordering is a smell when the primary swallows exceptions —
   check whether the fallback is reachable at all.
3. When two code paths interpret the same setting (scheduler delay vs worker message),
   share ONE resolver so they can't disagree (`followup_templates.py`).

## Cascade trap, second bite: send rejection ≠ step consumed (2026-09-04)

The drip step CAS commits BEFORE the send. A Telnyx rejection (account balance
went negative → HTTP 403 on every send) raised → 500 → Cloud Tasks retry → the retry
found `current_step` already bumped and sent the NEXT step → 9 enrollments were walked to
"completed" in minutes with nothing delivered. Same shape as the 2026-05-22 datetime
cascade — the fix then only removed *that* exception, not the structural trap.

**Rules:**
1. Any claim-before-send path must hand the claim back on a *definitive* rejection
   (`HTTPStatusError`) before re-raising, and must NOT re-raise on an *ambiguous* failure
   (timeout) — mirror `followup_worker` / `DripCampaignService._unclaim_step`.
2. When an outage hits, check for burned enrollments: `drip_enrollments` completed with
   fewer stored `drip-{id}` messages than steps. Repair = reset `current_step` to the stored
   count, `status='active'`, reschedule via `_schedule_step` (scratch script existed 09-04).
3. Log the provider's error body on rejection. "403 Forbidden" alone cost an hour of
   diagnosis; `GET /v2/balance` = -$0.04 was the answer (Telnyx code **20012**: "account
   has been deactivated. It may be out of funds" — account-wide, every tenant).

## "Answers and stops": the formatter, not the model, was dropping the question (2026-09-04)

**Symptom (tenant 3):** SMS replies used to end with a follow-up question; now they answer
and stop. Weekly stats confirmed it (Telnyx-assistant replies 90% question-ending → our
app's replies 45-54%) after inbound SMS moved from the Telnyx assistant to our app on
2026-08-26.

**Root cause:** `_format_sms_response` kept only the first ≤160-char sentence group of any
longer reply ("could be enhanced to send multiple" — it never was). The model DID ask the
question (raw replies: 10/12 ended with "?", avg 196 chars); the send path cut it off. The
stored message is the truncated one, so the conversation log looked exactly like what the
customer got and nothing flagged it.

**Rules:**
1. When output quality "changed" without a prompt change, check what happens AFTER the
   model: formatting, truncation, splitting. Reproduce with the real prompt + model on real
   turns (scratchpad `sms_reply_eval.py` pattern: before/after, count `endswith("?")`).
2. A silent single-segment SMS cap is a bug, not a feature — carriers concatenate to 1600
   chars and the tenant's own templates are >160. Cap at `MAX_SMS_LENGTH_LONG`, at a
   sentence boundary.
3. Each channel prompt path (v1, v2 direct, v2 assembled) needs the same conversation-flow
   rule; the chat channel had it, SMS never did. When a behaviour lives in a channel
   instruction block, grep every `compose_prompt_*` for it.
4. Know who answers each channel per tenant: `messages.metadata->>'source'`
   (`telnyx_ai_assistant` = Telnyx replied, NULL = our app). A change in that mix is a
   product-behaviour change even with zero prompt edits.

## Keyword matching by substring unsubscribed parents who said "Weekends" (2026-12-01)

**Symptom:** Inbound texts in Telnyx with no row in `messages`. Not dropped: the compliance
handler classified them as STOP/START and returned early (never stored, never answered).

**Root cause:** `any(k in message_lower for k in STOP_KEYWORDS)` is a SUBSTRING test.
"end" is inside "weekends", "send", "attend"; "quit" inside "quite"; "start"/"yes" inside
any sentence. 33 tenant-3 leads were opted out and drip-cancelled since 08-26 (the day our
app took over SMS from the Telnyx assistant, so the bug had never run before).

**Rules:**
1. SMS keywords match the WHOLE message (trimmed, case- and punctuation-insensitive), never
   a substring. Sentence-form intent belongs in an explicit phrase list (DNC_PHRASES).
2. Keyword tests need NEGATIVE cases from real traffic ("Weekends", "send me info"); the
   old suite only had exact keywords + one sentence that happened to contain none.
3. An early return that "responds" must actually send, or not swallow the message. The
   opt-in branch returned a reply nobody sent, so "Yes" vanished.
4. Cross-check app opt-outs against Telnyx `/v2/messaging_optouts`: a genuine STOP shows up
   in both. Telnyx MASKS the last 4 digits there, so match by prefix.

## A row committed before a step that can raise is duplicated by every retry (2026-12-01)

**Symptom:** Telnyx out of funds (403) for 7 hours; one tenant-3 conversation showed 92
messages on the dashboard while the customer received 3.

**Root cause:** `process_inbound_sms` committed the inbound text, then the AI reply, THEN
sent. The send raised, the worker 500'd, and Cloud Tasks (100 attempts, 1 h max backoff)
re-ran the whole method: another inbound copy, another LLM call, another unsent reply.
The Redis dedup in the webhook only guards ENQUEUE, never a retry of the same task.

**Rules:**
1. Any Cloud Tasks handler must be idempotent per provider message ID: look for what an
   earlier attempt already stored and resume from there.
2. Record an outbound message only AFTER the provider accepts it, stamped with the
   provider's message id (+ `in_reply_to`). Then "is it stored?" == "was it sent?".
3. After a successful send, never raise: a retry would text the customer twice. Log a
   failed write and return success.

## Check-then-insert with no unique index = duplicate rows = MultipleResultsFound forever (2026-12-01)

**Symptom:** Drip enrollment 985 500'd on every retry: `MultipleResultsFound` from
`SmsOptInRepository.get_by_phone` (`scalar_one_or_none`).

**Root cause:** `OptInService.opt_in/opt_out` looked up a row, then inserted if none.
`sms_opt_ins` had no unique index on (tenant_id, phone_number), so a drip and a follow-up
opting in the same new email lead at 13:00 inserted two rows ~50 ms apart (two phones,
2026-09-13 and 09-15). Every lookup for those phones then raised - including `opt_out`,
whose caller swallows the error, so a STOP from them would never have been recorded.

**Rules:**
1. "One row per X" must be a UNIQUE index, not a code convention. Writers then upsert
   (`INSERT ... ON CONFLICT DO UPDATE`) in one statement; never look-then-insert.
2. Same class as the Aug 26 prompt-bundle crash: when a `scalar_one_or_none()` lookup
   blows up, count the duplicates table-wide before fixing the one row.
3. Prod's `alembic_version` ('add_sms_templates') is NOT in this repo: don't run
   `alembic upgrade` against prod. Apply targeted, idempotent SQL by hand (CREATE UNIQUE
   INDEX CONCURRENTLY IF NOT EXISTS, check `pg_index.indisvalid`), and still add a
   migration with the same idempotent SQL so other databases converge.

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
- [ ] Deploy; then `scripts/repair_drip_enrollments.py --tenant 3 880 912 926 927 928 930 931 932 933 --apply`.

### Not fixable in code (needs Dustin)
- **Telnyx account balance is -$0.04 with credit limit $0.00** → every outbound SMS for
  every tenant gets HTTP 403 since 13:00 UTC 2026-09-04. Add funds / enable auto-recharge.
  Pending sends (lead 4936 follow-up, repaired drips) self-retry every 15 min after deploy.
- Tenant 1 has `followup_initial_message = "you rang?"` and a template keyed `"x"` — with
  templates now authoritative, an email lead for ConvoPro with an unmatched subject would
  get "you rang?". Clear/replace it in Settings → SMS.
- Tenant 3's number +12817679141 has voice `connection_id` 2874870294063875315 ("spanish",
  tenant 1's) instead of 2883082129355310357 — calls worked yesterday, but it's drift.
- Tenants 1 and 2 both have dustin.yates143@gmail.com as Gmail → every Gmail push for it
  errors "Multiple rows were found" (`email_webhooks` / `process_gmail_notification`).

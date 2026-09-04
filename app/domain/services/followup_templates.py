"""Resolve a tenant's configured follow-up SMS template for a lead.

Tenants configure "Auto-Reply Templates" in Settings → SMS → "SMS Follow-up for
Email Leads". They live in ``tenant_sms_configs.settings["followup_subject_templates"]``
as ``{key: {"message": str, "delay_minutes": int}}`` (a bare string value is the
legacy message-only form). A key is either

* an email-subject phrase, e.g. ``"New Lead from Meta Lead Form Ad"`` — applies when
  the lead's ``email_subject`` *starts with* the phrase (case-insensitive, after
  stripping ``Re:``/``Fwd:``-style reply prefixes — the same rule the email lead
  capture uses for its subject prefixes, so "the prefix that captured the lead
  picks its template"; prefix rather than substring so a short or sloppy key
  can't match unrelated subjects), or
* a source default, e.g. ``"__voice_call_default"`` — applies to leads from that
  source when no subject phrase matched.

Both the scheduler (which template's *delay* to use) and the worker (which
template's *message* to send) must pick the same template, so the matching lives
here, in pure functions with no DB access.
"""

from __future__ import annotations

SOURCE_DEFAULT_PREFIX = "__"
SOURCE_DEFAULT_SUFFIX = "_default"

# Reply/forward markers stripped (repeatedly) from the front of a subject before
# matching, mirroring EmailService._should_capture_lead_from_subject.
_REPLY_PREFIXES = ("fwd:", "re:", "fw:", "fyi:")


def normalize_subject(subject: str | None) -> str:
    """Lower-case, trim, and strip stacked ``Re:``/``Fwd:`` markers."""
    cleaned = subject.strip().lower() if isinstance(subject, str) else ""
    while True:
        for marker in _REPLY_PREFIXES:
            if cleaned.startswith(marker):
                cleaned = cleaned[len(marker):].strip()
                break
        else:
            return cleaned

TemplateData = dict | str


def resolve_followup_template(
    sms_settings: dict | None,
    lead_extra_data: dict | None,
) -> tuple[str | None, TemplateData | None]:
    """Return ``(key, template_data)`` for the template that applies to this lead.

    Precedence: subject phrase (longest matching phrase wins, so a more specific
    phrase beats a shorter one contained in it) → ``__{source}_default`` →
    ``(None, None)``.
    """
    if not isinstance(sms_settings, dict):
        return None, None
    templates = sms_settings.get("followup_subject_templates")
    if not isinstance(templates, dict) or not templates:
        return None, None

    extra = lead_extra_data if isinstance(lead_extra_data, dict) else {}

    subject = normalize_subject(extra.get("email_subject"))
    if subject:
        best_key: str | None = None
        best_len = -1
        for key in templates:
            if not isinstance(key, str) or key.startswith(SOURCE_DEFAULT_PREFIX):
                continue
            phrase = key.strip().lower()
            if phrase and subject.startswith(phrase) and len(phrase) > best_len:
                best_key, best_len = key, len(phrase)
        if best_key is not None:
            return best_key, templates[best_key]

    source = extra.get("source")
    if isinstance(source, str) and source:
        source_key = f"{SOURCE_DEFAULT_PREFIX}{source}{SOURCE_DEFAULT_SUFFIX}"
        if templates.get(source_key):
            return source_key, templates[source_key]

    return None, None


def template_message(template_data: TemplateData | None) -> str | None:
    """The message text of a template entry, or None if it has none."""
    if isinstance(template_data, dict):
        message = template_data.get("message")
    else:
        message = template_data
    if isinstance(message, str) and message.strip():
        return message
    return None


def template_delay_minutes(template_data: TemplateData | None) -> int | None:
    """The per-template send delay, or None if the entry doesn't set one."""
    if not isinstance(template_data, dict):
        return None
    delay = template_data.get("delay_minutes")
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay < 0:
        return None
    return int(delay)


def render_followup_message(template: str, lead_name: str | None) -> str:
    """Fill ``{name}`` / ``{first_name}`` placeholders ("there" when unknown)."""
    name = (lead_name or "").strip()
    first_name = name.split()[0] if name else ""
    message = template.replace("{name}", name or "there")
    return message.replace("{first_name}", first_name or "there")

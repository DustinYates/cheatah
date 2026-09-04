"""FollowUpService.schedule_followup picks the delay from the SAME template the
worker will send (subject phrase → __{source}_default), else the global setting.
Cloud Tasks and the DB are mocked."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.domain.services import followup_service as fs
from app.domain.services.followup_service import FollowUpService

SETTINGS = {
    "followup_enabled": True,
    "followup_delay_minutes": 5,
    "followup_subject_templates": {
        "New Lead from Meta Lead Form Ad": {"message": "Hi {first_name}", "delay_minutes": 1},
        "__voice_call_default": {"message": "Missed your call", "delay_minutes": 2},
        "Legacy string": "no delay here",
    },
}


def _service(lead_extra, settings=SETTINGS):
    svc = FollowUpService(AsyncMock())
    lead = MagicMock()
    lead.id = 42
    lead.phone = "+15551234567"
    lead.extra_data = lead_extra
    svc.lead_repo = MagicMock()
    svc.lead_repo.get_by_id = AsyncMock(return_value=lead)
    svc.should_schedule_followup = AsyncMock(return_value=True)
    config = MagicMock()
    config.settings = settings
    svc._get_sms_config = AsyncMock(return_value=config)
    return svc


async def _scheduled_delay_seconds(svc) -> int:
    cloud_tasks = MagicMock()
    cloud_tasks.create_task_async = AsyncMock(return_value="projects/p/locations/l/queues/q/tasks/t1")
    with patch.object(fs, "CloudTasksClient", return_value=cloud_tasks), \
         patch.object(fs.settings, "cloud_tasks_worker_url", "https://worker.example/workers/process-sms"):
        task = await svc.schedule_followup(tenant_id=3, lead_id=42)
    assert task is not None
    call = cloud_tasks.create_task_async.await_args
    assert call.kwargs["url"] == "https://worker.example/workers/followup"
    return call.kwargs["delay_seconds"]


@pytest.mark.parametrize(
    "lead_extra, expected_minutes",
    [
        ({"source": "email", "email_subject": "Fwd: New Lead from Meta Lead Form Ad"}, 1),
        ({"source": "voice_call"}, 2),
        ({"source": "email", "email_subject": "Legacy string"}, 5),   # legacy value: no delay → global
        ({"source": "email", "email_subject": "Unmatched subject"}, 5),
        ({"source": "chatbot"}, 5),
    ],
    ids=["subject-template", "source-default", "legacy-string-template", "no-match", "no-source-default"],
)
async def test_delay_follows_resolved_template_else_global(lead_extra, expected_minutes):
    svc = _service(lead_extra)
    assert await _scheduled_delay_seconds(svc) == expected_minutes * 60


async def test_default_delay_when_no_settings():
    svc = _service({"source": "email"}, settings=None)
    assert await _scheduled_delay_seconds(svc) == FollowUpService.DEFAULT_DELAY_MINUTES * 60

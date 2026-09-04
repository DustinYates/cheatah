"""Every SMS reply prompt must carry the conversation-flow block.

SMS replies used to answer and stop because, unlike web chat, the SMS prompts
(v1, v2 direct `sms_prompt`, v2 assembled) never told the model to keep the
conversation going. These lock in that all three paths append the block, and
that it is absent when no prompt is configured at all.
"""

from unittest.mock import AsyncMock, MagicMock

from app.domain.services.prompt_service import PromptService

MARKER = "SMS CONVERSATION STYLE"


def _service():
    svc = PromptService(AsyncMock())
    svc.prompt_config_repo = MagicMock()
    return svc


async def test_v2_direct_sms_prompt_gets_flow_block():
    svc = _service()
    svc._get_channel_prompt = AsyncMock(return_value="TENANT SMS PROMPT")
    svc._get_critical_base_rules_for_tenant = AsyncMock(return_value="RULES\n")

    prompt = await svc.compose_prompt_v2_sms(3)

    assert prompt.startswith("RULES\nTENANT SMS PROMPT")
    assert MARKER in prompt
    assert prompt.index("TENANT SMS PROMPT") < prompt.index(MARKER)
    assert "Never send a dead-end reply" in prompt
    assert "not interested" in prompt  # the no-question exception is spelled out


async def test_v2_assembled_sms_prompt_gets_flow_block():
    svc = _service()
    svc._get_channel_prompt = AsyncMock(return_value=None)
    svc.compose_prompt_v2 = AsyncMock(return_value="ASSEMBLED")

    prompt = await svc.compose_prompt_v2_sms(237)

    svc.compose_prompt_v2.assert_awaited_once_with(237, channel="sms", context=None)
    assert prompt.startswith("ASSEMBLED")
    assert MARKER in prompt


async def test_v2_sms_returns_none_when_nothing_configured():
    svc = _service()
    svc._get_channel_prompt = AsyncMock(return_value=None)
    svc.compose_prompt_v2 = AsyncMock(return_value=None)

    assert await svc.compose_prompt_v2_sms(999) is None


async def test_v1_sms_prompt_gets_flow_block_after_constraints():
    svc = _service()
    svc.compose_prompt_v2_sms = AsyncMock(return_value=None)
    svc.compose_prompt = AsyncMock(return_value="V1 BASE")

    prompt = await svc.compose_prompt_sms(2)

    assert prompt.startswith("V1 BASE")
    assert "IMPORTANT SMS CONSTRAINTS" in prompt
    assert prompt.index("IMPORTANT SMS CONSTRAINTS") < prompt.index(MARKER)


async def test_flow_block_asks_for_one_question_and_no_markdown():
    block = _service()._sms_conversation_instructions()
    assert "ONE short question" in block
    assert "Ask only ONE question per message" in block
    assert "No markdown" in block
    # The block is appended for every tenant, so it must stay vertical-neutral.
    assert "swim" not in block.lower()

"""Agent construction, execution, and delegation interfaces."""

from roboz.agent._execution_context import get_active_agent_stack
from roboz.agent.background_agent import (
    BackgroundAgentContext,
    BackgroundAgentPhase,
    BackgroundAgentState,
    BackgroundAgentStatus,
    run_background_agent,
)
from roboz.agent.core import Agent, DefaultTool
from roboz.agent.prompt_llm_tool import PromptLLMContext, prompt_llm
from roboz.agent.nested_agent import run_nested_agent
from roboz.agent.self_inspection import (
    OwnAgentContext,
    SelfInspection,
    inspect_self,
)
from roboz.agent.subagents import (
    SubagentsContext,
    control_subagents,
    read_shared_notes,
)
from roboz.models import AgentMode

__all__ = [
    "Agent",
    "AgentMode",
    "BackgroundAgentContext",
    "BackgroundAgentPhase",
    "BackgroundAgentState",
    "BackgroundAgentStatus",
    "DefaultTool",
    "OwnAgentContext",
    "SelfInspection",
    "SubagentsContext",
    "control_subagents",
    "get_active_agent_stack",
    "inspect_self",
    "PromptLLMContext",
    "prompt_llm",
    "read_shared_notes",
    "run_background_agent",
    "run_nested_agent",
]

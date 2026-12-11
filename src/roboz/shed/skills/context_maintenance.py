"""Context window status and on-demand compaction."""

from roboz.skill import Skill
from roboz.shed.tools.compactification import get_maintain_context_tool
from roboz.llm import EndpointLike
from roboz.runtime import EventPipe


def context_maintenance_skill(
    *,
    endpoint: EndpointLike,
    threshold_percent: float,
    pipe: EventPipe | None = None,
    timeout_s: float | None = None,
) -> Skill:
    """Build the context maintenance skill with the same options as its tool."""
    return Skill(
        name="context_maintenance",
        description=(
            "Report how much of the context window is used and compact the "
            "conversation on request."
        ),
        instructions=(
            "Use maintain_context to answer questions about context usage: tokens "
            "used out of the context window, the automatic compaction threshold, "
            "and the headroom before it. Call it with compact=true when the user "
            "asks to compact, or when a finished phase of work leaves the earlier "
            "history irrelevant. Compaction replaces everything after the startup "
            "instructions with a summary, so finish what you are doing with the "
            "details first. Conversation history is also compacted automatically "
            "at the threshold."
        ),
        tools=[
            get_maintain_context_tool(
                endpoint=endpoint,
                threshold_percent=threshold_percent,
                pipe=pipe,
                timeout_s=timeout_s,
            )
        ],
    )

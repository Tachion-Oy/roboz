"""An agent accepts constructed skills, not their factories."""

from roboz import Agent
from roboz.llm import MockLLMEndpoint
from roboz.shed.skills import filesystem_skill

Agent(
    name="files",
    system_prompt="Work on files.",
    agent_endpoint=MockLLMEndpoint([]),
    skills=[filesystem_skill],
)

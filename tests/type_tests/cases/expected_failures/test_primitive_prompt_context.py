"""The prompt context requires a chat endpoint."""

from roboz.agent import PromptLLMContext
from roboz.llm import MockTranscriptionEndpoint
from roboz.runtime import EventPipe

PromptLLMContext(
    endpoint=MockTranscriptionEndpoint([]), active_tools=(), pipe=EventPipe()
)

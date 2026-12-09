"""Endpoints reject clients without the specified OpenAI-compatible operations."""

from roboz.llm import LLMEndpoint

LLMEndpoint(client=object(), api_name="test", model_name="chat")

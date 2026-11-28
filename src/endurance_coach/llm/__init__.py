"""Bounded local-model interaction and agent orchestration."""

from endurance_coach.llm.client import ChatClient, ChatRequest
from endurance_coach.llm.ollama import OllamaChatClient
from endurance_coach.llm.runtime import (
    AgentClientError,
    AgentIterationLimitError,
    AgentProtocolError,
    AgentRuntime,
    AgentRuntimeError,
    AgentToolError,
)

__all__ = [
    "AgentClientError",
    "AgentIterationLimitError",
    "AgentProtocolError",
    "AgentRuntime",
    "AgentRuntimeError",
    "AgentToolError",
    "ChatClient",
    "ChatRequest",
    "OllamaChatClient",
]

"""Provider-agnostic contracts for chat-model interaction."""

from dataclasses import dataclass
from typing import Any, Protocol

from endurance_coach.domain.models import ToolDefinition


@dataclass(frozen=True)
class ChatRequest:
    """One bounded chat request issued by the coaching runtime."""

    model: str
    messages: list[dict[str, Any]]
    temperature: float
    context_length: int
    max_output_tokens: int
    tools: list[ToolDefinition] | None = None
    response_schema: dict[str, Any] | None = None


class ChatClient(Protocol):
    """Model-provider boundary consumed by the coaching runtime."""

    def complete(self, request: ChatRequest) -> Any:
        """Return one assistant message for a provider-neutral request."""


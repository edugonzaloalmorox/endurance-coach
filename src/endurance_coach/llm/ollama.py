"""Ollama adapter for the provider-agnostic chat client contract."""

from collections.abc import Mapping
from typing import Any

import ollama

from endurance_coach.llm.client import ChatRequest


class OllamaChatClient:
    """Translate generic chat requests to the Ollama Python client."""

    def __init__(self, host: str, client: Any | None = None) -> None:
        self._client = client or ollama.Client(host=host)

    def complete(self, request: ChatRequest) -> Any:
        """Execute a chat request and return its assistant message."""
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": request.messages,
            "think": False,
            "options": {
                "temperature": request.temperature,
                "num_ctx": request.context_length,
                "num_predict": request.max_output_tokens,
            },
        }
        if request.response_schema is not None:
            payload["format"] = request.response_schema
        if request.tools is not None:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in request.tools
            ]
        response = self._client.chat(**payload)
        if isinstance(response, Mapping):
            return response.get("message")
        return getattr(response, "message", None)


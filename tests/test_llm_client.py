"""Provider boundary and prompt behavior for model-agnostic LLM orchestration."""

import json

from endurance_coach.llm import ChatRequest, OllamaChatClient
from endurance_coach.llm.prompts import SYSTEM_PROMPT, initial_messages, user_prompt
from endurance_coach.llm.protocol import tool_definition


class RecordingOllamaSdk:
    """Capture the provider payload without contacting an Ollama server."""

    def __init__(self) -> None:
        self.payload = None

    def chat(self, **payload):
        self.payload = payload
        return {"message": {"role": "assistant", "content": "ok"}}


def test_ollama_adapter_translates_generic_chat_request():
    sdk = RecordingOllamaSdk()
    client = OllamaChatClient("http://unused.test", client=sdk)
    schema = {"type": "object"}

    message = client.complete(
        ChatRequest(
            model="model-name",
            messages=[{"role": "user", "content": "hello"}],
            temperature=0.1,
            context_length=4096,
            max_output_tokens=256,
            tools=[tool_definition()],
            response_schema=schema,
        )
    )

    assert message == {"role": "assistant", "content": "ok"}
    assert sdk.payload == {
        "model": "model-name",
        "messages": [{"role": "user", "content": "hello"}],
        "think": False,
        "options": {"temperature": 0.1, "num_ctx": 4096, "num_predict": 256},
        "format": schema,
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "load_skill",
                    "description": (
                        "Load the validated instructions for one discovered coaching skill."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": (
                                    "Exact name of a discovered coaching skill."
                                ),
                            }
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
            }
        ],
    }


def test_prompts_expose_system_text_and_deterministic_user_context():
    context = {"athlete_request": "Easy ride?", "missing_value": None}

    messages = initial_messages(context)

    assert messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert messages[1] == {"role": "user", "content": user_prompt(context)}
    assert json.loads(messages[1]["content"]) == context
    assert messages[1]["content"] == (
        '{"athlete_request":"Easy ride?","missing_value":null}'
    )

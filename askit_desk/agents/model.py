"""Chat requests for structured data and tool calls using the configured provider."""

import json
import os
from pathlib import Path
from typing import TypedDict

import httpx
from dotenv import dotenv_values
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ValidationError

from askit_desk.observability.tracing import trace_span


PROJECT = Path(__file__).resolve().parents[2]
MODEL_TIMEOUT_SECONDS = 30.0


class ModelUnavailable(RuntimeError):
    """A provider configuration or transport failure safe to report to the caller."""


def structured_output[T: BaseModel](
    *, system_prompt: str, payload: dict, output_type: type[T], schema_name: str,
) -> T | None:
    """Return a validated result, or None for a refusal or malformed output."""
    messages = _messages(system_prompt, json.dumps(payload))
    return _structured_chat(messages, output_type, schema_name)


def _messages(system_prompt: str, user_text: str) -> list[dict]:
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_text}]


def _structured_chat[T: BaseModel](messages: list[dict], output_type: type[T], schema_name: str) -> T | None:
    schema = output_type.model_json_schema()
    message = _chat(
        messages,
        openai_options={"response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": schema, "strict": True},
        }},
        ollama_options={"format": schema},
    )
    if message is None:
        return None
    try:
        return output_type.model_validate_json(message.get("content"))
    except ValidationError:
        return None


def request_tool_arguments(system_prompt: str, question: str, tool: BaseTool) -> dict | None:
    """Accept exactly one completed call to the tool offered for this turn."""
    call = request_tool_call(system_prompt, question, tool)
    return call["arguments"] if call else None


class ToolCall(TypedDict):
    arguments: dict
    messages: list[dict]


def request_tool_call(system_prompt: str, question: str, tool: BaseTool) -> ToolCall | None:
    """Keep the assistant's original tool call so its result can be returned on the next turn."""
    messages = _messages(system_prompt, question)
    options = {"tools": [convert_to_openai_tool(tool)]}
    message = _chat(messages, openai_options=options, ollama_options=options)
    calls = message.get("tool_calls") if message else None
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        return None
    function = calls[0].get("function")
    if not isinstance(function, dict) or function.get("name") != tool.name:
        return None
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if not isinstance(arguments, dict):
        return None
    assistant = {"role": "assistant", "content": message.get("content") or "", "tool_calls": calls}
    return {"arguments": arguments, "messages": [*messages, assistant]}


def read_tool_result[T: BaseModel](call: ToolCall, result: dict, output_type: type[T]) -> T | None:
    """Send retrieved evidence as a tool result; this final turn has no tools enabled."""
    original = call["messages"][-1]["tool_calls"][0]
    reply = {"role": "tool", "content": json.dumps(result)}
    if original.get("id"):
        reply["tool_call_id"] = original["id"]
    else:
        reply["tool_name"] = original["function"]["name"]
    return _structured_chat([*call["messages"], reply], output_type, "knowledge_answer")


@trace_span("model.request")
def _chat(messages: list[dict], *, openai_options: dict, ollama_options: dict) -> dict | None:
    settings = dotenv_values(PROJECT / ".env") | os.environ
    provider = settings.get("ASKIT_LLM_PROVIDER", "ollama")
    model = settings.get("ASKIT_LLM_MODEL")
    if not model:
        raise ModelUnavailable("Set ASKIT_LLM_MODEL to a model that supports structured output.")

    headers = {}
    if provider == "ollama":
        url = "http://127.0.0.1:11434/api/chat"
        body = {"model": model, "messages": messages, **ollama_options, "stream": False,
                "options": {"temperature": 0}}
    elif provider == "openai":
        key = settings.get("OPENAI_API_KEY")
        if not key:
            raise ModelUnavailable("Configure OPENAI_API_KEY for the selected OpenAI provider.")
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {key}"}
        body = {"model": model, "messages": messages, **openai_options}
    else:
        raise ModelUnavailable("Set ASKIT_LLM_PROVIDER to ollama or openai.")

    try:
        with httpx.Client(timeout=MODEL_TIMEOUT_SECONDS, trust_env=provider == "openai") as client:
            response = client.post(url, json=body, headers=headers)
            response.raise_for_status()
    except httpx.HTTPError:
        raise ModelUnavailable("The configured model is unavailable.") from None

    try:
        data = response.json()
        if provider == "openai":
            choice = data["choices"][0]
            completed = ("stop", "tool_calls") if "tools" in openai_options else ("stop",)
            if choice["finish_reason"] not in completed or choice["message"].get("refusal"):
                return None
            message = choice["message"]
        else:
            if data.get("done") is not True or data.get("done_reason", "stop") != "stop":
                return None
            message = data["message"]
        return message if isinstance(message, dict) else None
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        # A malformed provider envelope or invalid structured decision cannot advance a write.
        return None

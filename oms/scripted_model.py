"""A scripted model for tests, through the gateway's `scripted` provider (N1).

Instead of a fake HTTP server per test file, a test writes what the model says:

    from scripted_model import scripted_provider, say, call

    scripted_provider(client, "alpha", [
        call("search_objects", {"object_type_id": "customer"}, round=0),
        say("Two gold customers [cust-0] [cust-2].", last_tool_name="search_objects"),
    ], provider_id="scripted")

Each rule may match on `round` (the request's index within one tool loop, from 0),
`last_user_contains` (text in the last user message) and `last_tool_name` (the tool whose result
is the last message); the first rule that matches answers. The user's words stay the last user
message for the whole loop, so put a rule on `last_tool_name` before one on `last_user_contains`. A request no rule matches fails the
run with a gateway error (502) that says what was asked. The provider calls nothing: no network,
no secret. Its embeddings are hash vectors (`model_recordings.scripted_vector`), not semantic.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple

MATCH = ("round", "last_user_contains", "last_tool_name")


def _match(match: Dict[str, Any]) -> Dict[str, Any]:
    unknown = set(match) - set(MATCH)
    if unknown:
        raise TypeError(f"a rule matches only on {', '.join(MATCH)}, not {', '.join(sorted(unknown))}")
    return {key: value for key, value in match.items() if value is not None}


def say(text: str, **match: Any) -> Dict[str, Any]:
    """A rule whose reply is a final message."""
    rule: Dict[str, Any] = {"reply": {"content": text}}
    if match:
        rule["match"] = _match(match)
    return rule


def call(name: str, arguments: Optional[Dict[str, Any]] = None, *more: Tuple[str, Dict[str, Any]],
         **match: Any) -> Dict[str, Any]:
    """A rule whose reply calls a tool (and, with `more`, further tools in the same reply)."""
    calls = [{"name": name, "arguments": dict(arguments or {})}]
    calls += [{"name": extra_name, "arguments": dict(extra_arguments or {})} for extra_name, extra_arguments in more]
    rule: Dict[str, Any] = {"reply": {"tool_calls": calls}}
    if match:
        rule["match"] = _match(match)
    return rule


def scripted_configuration(rules: Iterable[Dict[str, Any]], *, model: str = "scripted-model",
                           tool_calling: Optional[str] = None, embedding_model: Optional[str] = None,
                           agent_default: bool = False, **extra: Any) -> Dict[str, Any]:
    configuration: Dict[str, Any] = {"script": list(rules), "default_model": model, **extra}
    if tool_calling:
        configuration["tool_calling"] = tool_calling
    if embedding_model:
        configuration["embedding_model"] = embedding_model
    if agent_default:
        configuration["agent_default"] = True
    return configuration


def scripted_provider(client: Any, project_id: str, rules: Iterable[Dict[str, Any]], *,
                      provider_id: Optional[str] = None, display_name: str = "Scripted model",
                      headers: Optional[Dict[str, str]] = None, expect: int = 201,
                      **configuration: Any) -> Dict[str, Any]:
    """Create a scripted provider in `project_id` through the API (needs `administer` there) and
    return it. `configuration` takes `model`, `tool_calling`, `embedding_model`, `agent_default`
    and any other configuration key."""
    body: Dict[str, Any] = {"project_id": project_id, "display_name": display_name, "provider_type": "scripted",
                            "configuration": scripted_configuration(rules, **configuration)}
    if provider_id:
        body["id"] = provider_id
    response = client.post("/models/gateway/providers", json=body, headers=headers or {})
    assert response.status_code == expect, f"scripted provider: expected {expect}, got {response.status_code} -> {response.text[:800]}"
    return response.json()


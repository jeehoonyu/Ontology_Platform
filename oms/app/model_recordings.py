"""Record, replay and scripted model providers, and prompted tool calling (N1 of PLAN_EVALS_ROUND_2026-12-28).

- A real provider (`openai_compatible`, `local_http`) whose configuration sets `"record": true`
  saves every chat and embedding exchange the gateway makes with it as a `ModelRecording`: the
  request body exactly as sent (tool results already masked, no headers, so no token) and the
  response body as received, under `configuration.recording_set` (the provider id when unset).
- A `replay` provider answers each request from the recording, in its project and its
  `recording_set`, whose request hash matches. A miss is a gateway error naming the hash.
- A `scripted` provider answers from rules written in its configuration (`script`), so a test
  can script a model without running a fake HTTP server. Its embeddings are vectors made from a
  hash of the text: deterministic, not semantic.
- `tool_calling: "prompted"` (any provider type) sends no `tools`: the tools and a strict JSON
  reply format go in the system message, and the reply is parsed back into tool calls.

The request hash covers the model, the messages, the tools and `tool_choice` (for embeddings the
model and the input texts), as canonical JSON with sorted keys. Sampling parameters
(temperature, seed, max_tokens) are not in it: a replay answers what was recorded whatever they
are.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Integer, JSON, String
from sqlalchemy.orm import Mapped, Session, mapped_column

from .database import Base

RECORDING_TYPES = frozenset({"openai_compatible", "local_http"})  # provider types that can record
LOCAL_MODEL_TYPES = frozenset({"scripted", "replay"})              # answer as a model, call nothing
TOOL_CALLING_MODES = ("native", "prompted")
MATCH_KEYS = frozenset({"round", "last_user_contains", "last_tool_name"})
SCRIPTED_EMBEDDING_DIMENSIONS = 64
RECORDING_SET_MAX = 200
RECORDINGS_LIST_MAX = 500
RECORDINGS_IMPORT_MAX = 1000


class ModelRecording(Base):
    __tablename__ = "model_recordings"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    provider_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    recording_set: Mapped[str] = mapped_column(String, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # "chat" or "embedding"
    model_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    request_hash: Mapped[str] = mapped_column(String, nullable=False, index=True)
    request: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    response: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)


class ReplayMiss(RuntimeError):
    """No recording, or no scripted rule, answers this request."""


# --- configuration --------------------------------------------------------------------------

def tool_calling(configuration: Optional[Dict[str, Any]]) -> str:
    mode = (configuration or {}).get("tool_calling") or "native"
    return mode if mode in TOOL_CALLING_MODES else "native"


def recording_set_of(provider: Any) -> Optional[str]:
    """The set a provider records into (when `record` is on) or replays from."""
    configuration = provider.configuration or {}
    name = configuration.get("recording_set")
    if isinstance(name, str) and name.strip():
        return name.strip()
    if provider.provider_type == "replay":
        return None
    return provider.id


def records(provider: Any) -> bool:
    return provider.provider_type in RECORDING_TYPES and bool((provider.configuration or {}).get("record"))


def configuration_errors(provider_type: str, configuration: Dict[str, Any]) -> List[str]:
    """Why a provider's configuration cannot be used, for the create route's 422."""
    errors: List[str] = []
    mode = configuration.get("tool_calling")
    if mode is not None and mode not in TOOL_CALLING_MODES:
        errors.append("configuration.tool_calling must be 'native' or 'prompted'")
    name = configuration.get("recording_set")
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > RECORDING_SET_MAX):
        errors.append(f"configuration.recording_set must be a name of 1 to {RECORDING_SET_MAX} characters")
    if configuration.get("record") and provider_type not in RECORDING_TYPES:
        errors.append("configuration.record is for openai_compatible and local_http providers")
    if provider_type == "replay" and not (isinstance(name, str) and name.strip()):
        errors.append("a replay provider names the recording_set it answers from")
    if provider_type == "scripted":
        script = configuration.get("script", [])
        if not isinstance(script, list):
            errors.append("configuration.script must be a list of rules")
        else:
            for index, rule in enumerate(script):
                errors.extend(f"configuration.script[{index}]: {problem}" for problem in _rule_errors(rule))
    return errors


def _rule_errors(rule: Any) -> List[str]:
    if not isinstance(rule, dict):
        return ["a rule is an object with `reply` and an optional `match`"]
    problems: List[str] = []
    match = rule.get("match") or {}
    if not isinstance(match, dict) or set(match) - MATCH_KEYS:
        problems.append(f"match takes only {', '.join(sorted(MATCH_KEYS))}")
    elif "round" in match and (not isinstance(match["round"], int) or isinstance(match["round"], bool) or match["round"] < 0):
        problems.append("match.round is a round index from 0")
    reply = rule.get("reply")
    if not isinstance(reply, dict) or ("content" in reply) == ("tool_calls" in reply):
        problems.append("reply holds either `content` or `tool_calls`")
    elif "content" in reply and not isinstance(reply["content"], str):
        problems.append("reply.content is text")
    elif "tool_calls" in reply:
        calls = reply["tool_calls"]
        if not isinstance(calls, list) or not calls or not all(
                isinstance(call, dict) and isinstance(call.get("name"), str) and call["name"]
                and isinstance(call.get("arguments", {}), dict) for call in calls):
            problems.append("reply.tool_calls is a list of {name, arguments} with arguments an object")
    return problems


# --- the request hash -----------------------------------------------------------------------

def _arguments(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _normal_message(message: Dict[str, Any]) -> Dict[str, Any]:
    normal: Dict[str, Any] = {"role": message.get("role"), "content": message.get("content") or ""}
    calls = message.get("tool_calls")
    if calls:
        normal["tool_calls"] = [{"id": (call or {}).get("id"),
                                 "name": ((call or {}).get("function") or {}).get("name"),
                                 "arguments": _arguments(((call or {}).get("function") or {}).get("arguments"))}
                                for call in calls]
    if message.get("tool_call_id") is not None:
        normal["tool_call_id"] = message.get("tool_call_id")
    return normal


def normalized_request(kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if kind == "embedding":
        texts = payload.get("input")
        return {"kind": "embedding", "model": payload.get("model"),
                "input": texts if isinstance(texts, list) else [texts]}
    return {"kind": "chat", "model": payload.get("model"),
            "messages": [_normal_message(item) for item in payload.get("messages") or [] if isinstance(item, dict)],
            "tools": payload.get("tools") or [], "tool_choice": payload.get("tool_choice")}


def request_hash(kind: str, payload: Dict[str, Any]) -> str:
    canonical = json.dumps(normalized_request(kind, payload), sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- recording and replay -------------------------------------------------------------------

def recording_row(provider: Any, kind: str, payload: Dict[str, Any], response: Dict[str, Any]) -> ModelRecording:
    return ModelRecording(
        id=f"model_recording_{uuid.uuid4().hex}", project_id=provider.project_id, provider_id=provider.id,
        recording_set=recording_set_of(provider) or provider.id, kind=kind, model_name=payload.get("model"),
        request_hash=request_hash(kind, payload), request=payload, response=response, created_at=int(time.time()),
    )


class _Target:
    """Who an imported recording is saved under: the importing provider, in the named set."""

    def __init__(self, provider: Any, recording_set: str):
        self.id, self.project_id, self.provider_type = provider.id, provider.project_id, provider.provider_type
        self.configuration = {"recording_set": recording_set}


def importing_provider(provider: Any, recording_set: str) -> Any:
    return _Target(provider, recording_set)


def save(db: Session, provider: Any, kind: str, payload: Dict[str, Any], response: Dict[str, Any]) -> None:
    """Keep one recording per request in a set: recording the same request again replaces it.
    Written in the caller's transaction, so a recording is kept with the run that made it."""
    row = recording_row(provider, kind, payload, response)
    existing = (db.query(ModelRecording)
                .filter(ModelRecording.project_id == row.project_id, ModelRecording.recording_set == row.recording_set,
                        ModelRecording.kind == kind, ModelRecording.request_hash == row.request_hash)
                .limit(1).one_or_none())
    if existing is not None:
        existing.provider_id, existing.request, existing.response = row.provider_id, row.request, row.response
        existing.created_at = row.created_at
    else:
        db.add(row)
    db.flush()


def replay(db: Optional[Session], provider: Any, kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The recorded response to this request, or ReplayMiss naming the hash that was missing."""
    name = recording_set_of(provider)
    digest = request_hash(kind, payload)
    if db is None:
        raise ReplayMiss("A replay provider needs a database session to read its recordings")
    if not name:
        raise ReplayMiss("A replay provider names the recording_set it answers from")
    query = db.query(ModelRecording).filter(
        ModelRecording.project_id == provider.project_id, ModelRecording.recording_set == name,
        ModelRecording.kind == kind, ModelRecording.request_hash == digest)
    source = (provider.configuration or {}).get("source_provider_id")
    if source:  # recorded by the source, or imported into this replay provider
        query = query.filter(ModelRecording.provider_id.in_([str(source), provider.id]))
    row = query.order_by(ModelRecording.created_at.desc(), ModelRecording.id).limit(1).one_or_none()
    if row is None:
        raise ReplayMiss(f"No {kind} recording in set '{name}' for request hash {digest}")
    return dict(row.response or {})


# --- scripted -------------------------------------------------------------------------------

def _last(messages: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
    """The last user message's text, and the name of the tool whose result is the last message."""
    last_user = next((str(item.get("content") or "") for item in reversed(messages) if item.get("role") == "user"), None)
    last_tool = None
    if messages and messages[-1].get("role") == "tool":
        call_id = messages[-1].get("tool_call_id")
        for item in reversed(messages):
            for call in item.get("tool_calls") or []:
                if (call or {}).get("id") == call_id:
                    last_tool = ((call or {}).get("function") or {}).get("name")
                    break
            if last_tool:
                break
    return last_user, last_tool


def scripted_response(configuration: Dict[str, Any], messages: List[Dict[str, Any]], round_index: int,
                      prompted: bool = False) -> Dict[str, Any]:
    """The first rule whose `match` fits this request, as an OpenAI-shaped chat response.

    `messages` are the gateway's own (native) messages, so `last_tool_name` reads the same in
    either tool-calling mode. In prompted mode a tool-call reply comes back as the JSON text a
    prompted model would write (the first call only, since the format holds one)."""
    last_user, last_tool = _last(messages)
    for rule in configuration.get("script") or []:
        match = rule.get("match") or {}
        if "round" in match and match["round"] != round_index:
            continue
        if "last_user_contains" in match and (last_user is None or str(match["last_user_contains"]) not in last_user):
            continue
        if "last_tool_name" in match and match["last_tool_name"] != last_tool:
            continue
        reply = rule.get("reply") or {}
        if "tool_calls" in reply:
            calls = [{"id": f"scripted_{round_index}_{index}", "type": "function",
                      "function": {"name": call["name"], "arguments": json.dumps(call.get("arguments") or {})}}
                     for index, call in enumerate(reply["tool_calls"])]
            if prompted:
                first = reply["tool_calls"][0]
                text = json.dumps({"tool": first["name"], "arguments": first.get("arguments") or {}})
                message: Dict[str, Any] = {"role": "assistant", "content": text}
                finish = "stop"
            else:
                message, finish = {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls"
        else:
            message, finish = {"role": "assistant", "content": str(reply.get("content") or "")}, "stop"
        return {"id": f"scripted-{round_index}", "choices": [{"index": 0, "finish_reason": finish, "message": message}],
                "usage": {}}
    raise ReplayMiss(f"No scripted rule matches round {round_index}"
                     + (f" after tool '{last_tool}'" if last_tool else "")
                     + (f" for the user message {last_user[:80]!r}" if last_user is not None else ""))


def scripted_vector(text: str, dimensions: int = SCRIPTED_EMBEDDING_DIMENSIONS) -> List[float]:
    """A unit vector made from SHA-256 of the text: the same text always gets the same vector, and
    similar texts get unrelated ones. For tests only: it carries no meaning."""
    values: List[float] = []
    counter = 0
    while len(values) < dimensions:
        block = hashlib.sha256(f"{counter}:{text}".encode("utf-8")).digest()
        values.extend((byte - 127.5) / 127.5 for byte in block)
        counter += 1
    values = values[:dimensions]
    norm = sum(value * value for value in values) ** 0.5 or 1.0
    return [round(value / norm, 8) for value in values]


# --- prompted tool calling ------------------------------------------------------------------

PROMPTED_FORMAT = (
    "To call a tool, reply with only a JSON object and nothing else: "
    '{"tool": "<tool name>", "arguments": {<arguments>}}. One tool call per reply; its result comes '
    "back in the next message. When you have the answer, reply with only "
    '{"answer": "<your answer>"}.'
)
PROMPTED_NO_TOOLS = 'No more tools can be called. Reply with only {"answer": "<your answer>"}.'


def _describe_tools(tools: List[Dict[str, Any]]) -> str:
    lines = ["You can use these tools:"]
    for tool in tools:
        function = tool.get("function") or {}
        lines.append(f"- {function.get('name')}: {function.get('description') or ''} Arguments (JSON Schema): "
                     + json.dumps(function.get("parameters") or {}, sort_keys=True))
    return "\n".join(lines)


def prompted_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The request a prompted provider is sent: no `tools` or `tool_choice`; the tools and the
    reply format at the end of the system message; earlier tool calls and their results written as
    the JSON and text messages a model without native tool calls reads."""
    tools = payload.get("tools") or []
    sent = {key: value for key, value in payload.items() if key not in {"tools", "tool_choice", "messages"}}
    messages: List[Dict[str, Any]] = []
    names: Dict[str, str] = {}
    for item in payload.get("messages") or []:
        if item.get("role") == "assistant" and item.get("tool_calls"):
            parts = []
            for call in item["tool_calls"]:
                function = (call or {}).get("function") or {}
                names[str((call or {}).get("id"))] = str(function.get("name") or "")
                parts.append(json.dumps({"tool": function.get("name"), "arguments": _arguments(function.get("arguments")) or {}},
                                        sort_keys=True))
            messages.append({"role": "assistant", "content": "\n".join(parts)})
        elif item.get("role") == "tool":
            name = names.get(str(item.get("tool_call_id")), "tool")
            messages.append({"role": "user", "content": f"Result of {name}:\n{item.get('content') or ''}"})
        else:
            messages.append({"role": item.get("role"), "content": item.get("content") or ""})
    if tools:
        instructions = _describe_tools(tools) + "\n\n" + PROMPTED_FORMAT
    elif names:  # tools were used and may not be any more
        instructions = PROMPTED_NO_TOOLS
    else:
        instructions = ""
    if instructions:
        if messages and messages[0].get("role") == "system":
            messages[0] = {"role": "system", "content": (messages[0]["content"] + "\n\n" + instructions).strip()}
        else:
            messages.insert(0, {"role": "system", "content": instructions})
    sent["messages"] = messages
    return sent


_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


def _unclosed_braces(text: str) -> int:
    """How many `{` the text leaves open, outside strings; -1 when it closes more than it opens
    or leaves a string or a `[` open."""
    depth = brackets = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets -= 1
        if depth < 0 or brackets < 0:
            return -1
    return -1 if in_string or brackets else depth


UNCLOSED_MAX = 3  # closing braces a reply may lack and still be read as the object it starts


def parse_prompted(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """The JSON object a prompted reply holds, or None: the whole reply, a fenced code block, or the
    text from the first `{` to the last `}`. A reply that is one object lacking only its last
    closing braces (at most UNCLOSED_MAX) is read as that object: qwen2.5 1.5B wrote
    `{"tool": "search_objects", "arguments": {...}}` one brace short, and the call was shown to
    the user as the answer (E1 of the file-data eval)."""
    if not isinstance(text, str):
        return None
    candidate = text.strip()
    fenced = _FENCE.match(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    attempts = [candidate, candidate[candidate.find("{"): candidate.rfind("}") + 1] if "{" in candidate else ""]
    if candidate.startswith("{"):
        missing = _unclosed_braces(candidate)
        if 0 < missing <= UNCLOSED_MAX:
            attempts.append(candidate + "}" * missing)
    for attempt in attempts:
        if not attempt:
            continue
        try:
            value = json.loads(attempt)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


_TOOL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")


def _call_object(candidate: str) -> Optional[Dict[str, Any]]:
    """The object `candidate` is, whole (at most UNCLOSED_MAX closing braces short), if it is
    shaped like a call's name; else None."""
    if not candidate.startswith("{"):
        return None
    attempts = [candidate] if candidate.endswith("}") else []
    missing = _unclosed_braces(candidate)
    if 0 < missing <= UNCLOSED_MAX:
        attempts.append(candidate + "}" * missing)
    for attempt in attempts:
        try:
            value = json.loads(attempt)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(value.get("name"), str) and _TOOL_NAME.match(value["name"]):
            return value
    return None


def text_tool_call(text: Optional[str], round_index: int) -> Optional[Dict[str, Any]]:
    """A tool call that a model with native tool calling wrote as its reply's text instead of
    as a call, or None. Small open models do this (E1 of PLAN_EVALS_ROUND_2026-12-28: llama3.2 3B
    and qwen2.5 1.5B on Ollama replied `{"name": "flag_customer", "parameters": {...}}`). Only a
    reply that is wholly one JSON object (bare or in one fenced block), or that ends with one
    after a sentence, shaped exactly like a call counts: a `name` and nothing but `parameters` or
    `arguments` beside it. Anything else is an answer, as written."""
    if not isinstance(text, str):
        return None
    candidate = text.strip()
    fenced = _FENCE.match(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    value = _call_object(candidate)
    if value is None:
        # A call that ends a reply after a sentence ("I'll try again with ... {"name": ...}"):
        # llama3.2 3B in the file-data eval wrote its retry that way four times in fifteen runs.
        # Only the reply's last object, starting at its `{"name"` and running to the reply's end.
        start = candidate.rfind('{"name"')
        if start > 0:
            value = _call_object(candidate[start:])
    if value is None:
        return None
    extra = set(value) - {"name"}
    if len(extra) != 1 or not extra <= {"parameters", "arguments"}:
        return None
    arguments = value[extra.pop()]
    if not isinstance(arguments, dict):
        return None
    return {"id": f"text_{round_index}", "type": "function",
            "function": {"name": value["name"], "arguments": json.dumps(arguments)}}


def prompted_response(response: Dict[str, Any], round_index: int) -> Dict[str, Any]:
    """A prompted model's response, with its reply read back as a native tool call or answer. A
    reply that is neither is the final answer, as written."""
    choices = response.get("choices") or []
    choice = dict((choices[0] if choices else {}) or {})
    message = dict(choice.get("message") or {})
    if message.get("tool_calls"):
        return response  # the model called natively after all
    parsed = parse_prompted(message.get("content"))
    if parsed is not None and isinstance(parsed.get("tool"), str) and parsed["tool"]:
        arguments = parsed.get("arguments", {})
        message = {"role": "assistant", "content": None, "tool_calls": [{
            "id": f"prompted_{round_index}", "type": "function",
            "function": {"name": parsed["tool"],
                         "arguments": json.dumps(arguments) if isinstance(arguments, dict) else arguments}}]}
        choice["finish_reason"] = "tool_calls"
    elif parsed is not None and "answer" in parsed:
        answer = parsed["answer"]
        message = {"role": "assistant", "content": answer if isinstance(answer, str) else json.dumps(answer)}
    choice["message"] = message
    return {**response, "choices": [choice, *choices[1:]]}


def recording_dict(row: ModelRecording, with_bodies: bool) -> Dict[str, Any]:
    item = {"id": row.id, "project_id": row.project_id, "provider_id": row.provider_id,
            "recording_set": row.recording_set, "kind": row.kind, "model_name": row.model_name,
            "request_hash": row.request_hash, "created_at": row.created_at}
    if with_bodies:
        item["request"], item["response"] = row.request or {}, row.response or {}
    return item

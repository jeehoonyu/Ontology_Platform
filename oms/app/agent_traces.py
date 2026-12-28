"""Agent run traces and "save as eval case" (G2 of PLAN_EVALS_ROUND_2026-12-28).

`GET /aip/agents/runs/{run_id}/trace` reads one agent run (an `aip_agents.AgentToolRun`) and the
model gateway run it names (`policy_summary.model.gateway_run_id`, stored by every model
invocation) as one ordered list of steps: the request, each model round with its time, tokens and
finish reason, each tool call with its arguments, time and a summary of its result (counts and
ids, never rows), each proposal, the answer, errors, and totals. A keyword run (no model) has no
rounds: its steps are the request, the agent's own tool calls, its proposals and its answer.

The trace is masked as the run and gateway-run reads are: rows and filter values on sensitive
properties for the reader's mask, and, for a run whose model read raw sensitive values
(`sensitive_context: "raw"`), the answer, the tool arguments, the proposal parameters and tool
error texts for a reader without `view_sensitive`.

`GET /aip/agents/{agent_id}/runs/summary` lists an agent's recent runs compactly, for a picker.

`POST /aip/agents/runs/{run_id}/eval-case` appends a model-mode case built from a model run to an
eval suite of the run's project and agent: its prompt, the tools it called (`expect_tools`), its
proposals (`expect_proposed_action`), optionally its tool arguments (`expect_tool_args`) and
answer phrases, `citations_from_tools: true`, and the earlier turns the run's model read (`history`, H4). It is built from what the caller reads, so a run
whose prompt, proposals or chosen arguments read as masked (`***`) is refused: a case of masked
values would test for `***`.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from . import aip_agents, aip_eval_runs, models, property_masking, semantic_scope
from .database import get_db
from .production_auth import Principal, require_permission
from .runtime import create_audit_log

router = APIRouter(tags=["aip_agents"])

IDS_MAX = 20
ERROR_MAX_CHARS = 300
PREVIEW_CHARS = 160
SUMMARY_LIST_MAX = 200
HIDDEN_TEXT = "[hidden: the model read sensitive values; only a reader cleared to see them reads this]"
_SUMMARY_KEYS = ("object_type_id", "count", "returned", "rows_considered", "op", "field", "group_by", "status",
                 "approval_request_id", "sandbox_proposal_id", "function_id", "action_type_id", "staged",
                 "requires_approval", "skipped_calls", "query")
_PROPOSING = ("APPROVAL_REQUIRED", "REVIEW_REQUIRED", "SANDBOXED")


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float)) or (isinstance(value, str) and len(value) <= 200)


def _run_for(db: Session, principal: Principal, run_id: str) -> aip_agents.AgentToolRun:
    """The run, if the caller may view its project; otherwise, and when missing, 404, so a refusal
    does not confirm that a run exists in another project."""
    row = db.get(aip_agents.AgentToolRun, run_id)
    if row is None or not row.project_id or not aip_eval_runs._may_view(db, principal, row.project_id):
        raise HTTPException(status_code=404, detail=f"Agent run '{run_id}' not found")
    return row


def _model(run: aip_agents.AgentToolRun) -> Dict[str, Any]:
    summary = run.policy_summary if isinstance(run.policy_summary, dict) else {}
    model = summary.get("model")
    return model if isinstance(model, dict) else {}


def _gateway_run(db: Session, run: aip_agents.AgentToolRun):
    """The gateway run a model invocation stored its id for, in the run's own project."""
    from . import model_gateway

    gateway_id = _model(run).get("gateway_run_id")
    if not gateway_id:
        return None
    row = db.get(model_gateway.ModelGatewayRun, str(gateway_id))
    return row if row is not None and row.project_id == run.project_id else None


def _is_error(call: Dict[str, Any]) -> bool:
    return call.get("policy_decision") in ("DENIED", "ERROR")


def _skipped(call: Dict[str, Any]) -> bool:
    from . import model_gateway

    return call.get("tool") == model_gateway.SKIPPED_CALLS_NAME


def _call_rounds(round_entries: List[Dict[str, Any]], gateway_calls: List[Dict[str, Any]]) -> Dict[str, int]:
    """Each gateway tool call's round: stored since G2; for an older run, rebuilt from how many
    calls each round asked for (calls run in order, and a capped round ends with its skip note)."""
    known = {str(call.get("id")): call["round"] for call in gateway_calls
             if isinstance(call, dict) and isinstance(call.get("round"), int)}
    if len(known) == len(gateway_calls):
        return known
    rounds: Dict[str, int] = {}
    queue = [call for call in gateway_calls if isinstance(call, dict)]
    for entry in round_entries:
        number, asked = entry.get("round"), entry.get("tool_calls") or 0
        taken = 0
        while queue and taken < asked and not queue[0].get("skipped"):
            rounds[str(queue.pop(0).get("id"))] = number
            taken += 1
        if queue and queue[0].get("skipped") and queue[0].get("id") == f"skipped_round_{number}":
            rounds[str(queue.pop(0).get("id"))] = number
    return rounds


def _result_summary(output: Any, citations: Any, *, is_error: bool, hide_text: bool) -> Dict[str, Any]:
    """What a tool returned, as counts and ids: never rows or properties. `ids` are the objects it
    returned; `citations` every id an answer may cite from it (objects, types, approval requests)."""
    output = output if isinstance(output, dict) else {}
    summary: Dict[str, Any] = {key: output[key] for key in _SUMMARY_KEYS
                               if key in output and output[key] is not None and _scalar(output[key])}
    for key in ("value", "output"):
        if key in output and _scalar(output[key]) and not isinstance(output.get(key), dict):
            summary[key] = output[key]
    rows = output.get("rows")
    if isinstance(rows, list):
        summary["row_count"] = len(rows)
    if isinstance(output.get("groups"), list):
        summary["group_count"] = len(output["groups"])
    ids: List[str] = []
    for item in (rows if isinstance(rows, list) else []):
        if isinstance(item, dict) and item.get("id") and str(item["id"]) not in ids:
            ids.append(str(item["id"]))
    if not ids and output.get("id") and not is_error:
        ids.append(str(output["id"]))
    cited: List[str] = []
    for citation in citations if isinstance(citations, list) else []:
        if not isinstance(citation, dict) or not citation.get("id"):
            continue
        if citation.get("type") == "ontology_object" and str(citation["id"]) not in ids:
            ids.append(str(citation["id"]))
        if str(citation["id"]) not in cited:
            cited.append(str(citation["id"]))
    summary["ids"] = ids[:IDS_MAX]
    if len(ids) > IDS_MAX:
        summary["ids_truncated"] = len(ids) - IDS_MAX
    summary["citations"] = cited[:IDS_MAX]
    if hide_text:
        # A search's query is the model's own words, which may quote what it read.
        summary.pop("query", None)
    if is_error:
        error = output.get("error")
        text = error if isinstance(error, str) else ("" if error is None else str(error))
        summary["error"] = HIDDEN_TEXT if hide_text and text else text[:ERROR_MAX_CHARS]
    return summary


def _hide_parameters(parameters: Any) -> Any:
    if isinstance(parameters, dict):
        return {key: property_masking.MASK_VALUE for key in parameters}
    return property_masking.MASK_VALUE if parameters is not None else None


def _reader(db: Session, principal: Principal, run: aip_agents.AgentToolRun):
    """The reader's mask, and whether this run's raw-context parts are hidden from them."""
    mask = property_masking.for_principal(db, principal, project_ids=[run.project_id])
    hidden = _model(run).get("sensitive_context") == "raw" and not _cleared(principal)
    return mask, hidden


def _cleared(principal: Principal) -> bool:
    return property_masking.can_view_sensitive(semantic_scope.effective_principal(principal))


def _proposal_view(item: Dict[str, Any], hidden: bool) -> Dict[str, Any]:
    parameters = item.get("parameters")
    return {
        "action_type_id": item.get("action_type_id"),
        "parameters": _hide_parameters(parameters) if hidden else parameters,
        "approval_request_id": item.get("approval_request_id"),
        "sandboxed": item.get("policy_decision") == "SANDBOXED" or bool(item.get("sandbox_proposal_id")),
        "sandbox_proposal_id": item.get("sandbox_proposal_id"),
        "policy_decision": item.get("policy_decision"),
        "requires_approval": bool(item.get("requires_approval")),
    }


def _tokens(usage: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(usage, dict) or not usage:
        return None
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens"))
    total = usage.get("total_tokens")
    if total is None and isinstance(prompt, (int, float)) and isinstance(completion, (int, float)):
        total = prompt + completion
    if prompt is None and completion is None and total is None:
        return None
    return {"input": prompt, "output": completion, "total": total}


def build_trace(db: Session, principal: Principal, run: aip_agents.AgentToolRun) -> Dict[str, Any]:
    mask, hidden = _reader(db, principal, run)
    model = _model(run)
    gateway = _gateway_run(db, run) if model else None
    agent = (db.query(models.AgentDefinition)
             .filter(models.AgentDefinition.id == run.agent_id, models.AgentDefinition.project_id == run.project_id)
             .first())
    is_model = bool(model)
    calls = [call for call in (run.tool_calls or []) if isinstance(call, dict)]
    proposals = [item for item in (run.proposed_actions or []) if isinstance(item, dict)]
    retrieval = run.retrieval if isinstance(run.retrieval, dict) else {}

    request: Dict[str, Any] = {
        "prompt": run.prompt,
        "agent_id": run.agent_id,
        "agent_name": agent.display_name if agent is not None else None,
        "mode": "model" if is_model else "keyword",
        "provider_id": model.get("provider_id"),
        "model_name": model.get("model_name"),
        "sensitive_context": model.get("sensitive_context", "none") if is_model else "none",
        "execution_job_id": run.execution_job_id,
        "retrieval": {
            "retrieved_object_count": retrieval.get("retrieved_object_count", 0),
            "object_types": [pack.get("object_type_id") for pack in retrieval.get("ontology_packs") or []
                             if isinstance(pack, dict)],
            "document_count": len(retrieval.get("documents") or []),
        },
    }
    if not is_model:
        first_input = next((call.get("input") for call in calls if isinstance(call.get("input"), dict)), {})
        request["parameters"] = first_input.get("parameters") or {}
    # The earlier turns the model read before the prompt (H4); a keyword run reads none.
    policy = run.policy_summary if isinstance(run.policy_summary, dict) else {}
    history = policy.get("history") if isinstance(policy.get("history"), dict) else {}
    request["history_turns"] = int(history.get("turns") or 0)
    if history.get("sent") and not history.get("used"):
        request["history_ignored"] = int(history["sent"])
    if request["history_turns"]:
        request["history_chars"] = history.get("chars")
        if aip_agents.history_hidden_for(policy, _cleared(principal)):
            policy = aip_agents.hide_history(policy)
        request["history"] = [item for item in (policy.get("history") or {}).get("messages") or []
                              if isinstance(item, dict)]

    # Model rounds, from the gateway run's trace.
    round_entries: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    gateway_output: Dict[str, Any] = {}
    if gateway is not None:
        gateway_output = gateway.output if isinstance(gateway.output, dict) else {}
        for entry in gateway.trace or []:
            if not isinstance(entry, dict) or entry.get("step") != "provider":
                continue
            if entry.get("status") == "FAILED":
                failures.append(entry)
            elif isinstance(entry.get("round"), int):
                round_entries.append(entry)
            elif entry.get("adapter") == "deterministic":
                round_entries.append({**entry, "round": 1, "tool_calls": 0, "finish_reason": "stop"})
    gateway_calls = [call for call in gateway_output.get("tool_calls") or [] if isinstance(call, dict)]
    call_round = _call_rounds(round_entries, gateway_calls)

    # Tool calls, each with its proposal right after it.
    pending = list(proposals)
    by_round: Dict[Optional[int], List[Dict[str, Any]]] = {}
    errors: List[Dict[str, Any]] = []
    tool_ms = 0
    executed = skipped = 0
    for index, stored in enumerate(calls):
        call = aip_agents._masked_call(db, mask, stored)
        error = _is_error(call)
        is_skip = _skipped(call)
        output = call.get("output")
        round_number = call_round.get(str(call.get("tool_call_id"))) if is_model else None
        arguments = call.get("input")
        if hidden and arguments is not None:
            arguments = property_masking.MASK_VALUE
        duration = call.get("duration_ms")
        if isinstance(duration, (int, float)):
            tool_ms += duration
        if is_skip:
            skipped += int((output or {}).get("skipped_calls") or 0) if isinstance(output, dict) else 0
        else:
            executed += 1
        step = {
            "kind": "tool_limit" if is_skip else "tool_call",
            "round": round_number,
            "index": index,
            "tool_call_id": call.get("tool_call_id"),
            "name": call.get("tool"),
            "type": call.get("type"),
            "arguments": None if is_skip else arguments,
            "duration_ms": duration,
            "is_error": error,
            "policy_decision": call.get("policy_decision"),
            "result": _result_summary(output, call.get("citations"), is_error=error, hide_text=hidden),
        }
        group = by_round.setdefault(round_number, [])
        group.append(step)
        if error:
            errors.append({"kind": "tool_limit" if is_skip else "tool_error", "round": round_number,
                           "tool": call.get("tool"), "tool_call_id": call.get("tool_call_id"),
                           "status": step["result"].get("status"), "message": step["result"].get("error", "")})
        proposes = (call.get("tool") == "propose_action" and not error) if is_model else (
            call.get("type") == "action" and call.get("policy_decision") in _PROPOSING)
        if proposes and pending:
            group.append({"kind": "proposal", "round": round_number, "tool_call_id": call.get("tool_call_id"),
                          **_proposal_view(pending.pop(0), hidden)})

    steps: List[Dict[str, Any]] = [{"kind": "request", **request}]
    model_ms = 0
    have_round_times = bool(round_entries)
    for entry in round_entries:
        number = entry["round"]
        group = by_round.pop(number, [])
        ran = sum(1 for step in group if step["kind"] == "tool_call")
        asked = entry.get("tool_calls") or 0
        duration = entry.get("duration_ms")
        if isinstance(duration, (int, float)):
            model_ms += duration
        else:
            have_round_times = False
        steps.append({
            "kind": "model_round",
            "round": number,
            "status": entry.get("status"),
            "finish_reason": entry.get("finish_reason"),
            "request_id": entry.get("request_id"),
            "duration_ms": duration,
            "finished_at": entry.get("at"),
            "tokens": _tokens(entry.get("usage")),
            "requested_tool_calls": asked,
            "ran_tool_calls": ran,
            "tool_calls": [step["name"] for step in group if step["kind"] == "tool_call"],
            "adapter": entry.get("adapter"),
        })
        steps.extend(group)
    for number in sorted(by_round, key=lambda value: (value is None, value or 0)):
        steps.extend(by_round[number])
    for item in pending:
        steps.append({"kind": "proposal", "round": None, "tool_call_id": None, **_proposal_view(item, hidden)})

    stopped = model.get("stopped") if is_model else None
    if stopped and stopped != "answered":
        errors.append({"kind": "stopped", "reason": stopped,
                       "message": f"the tool loop stopped early: {stopped}"})
        steps.append({"kind": "stopped", "reason": stopped})
    for entry in failures:
        failure = {"kind": "model_error", "error_type": entry.get("error_type"),
                   "message": (gateway.error or "")[:ERROR_MAX_CHARS] if gateway is not None else ""}
        errors.append(failure)
        steps.append({**failure, "finished_at": entry.get("at")})
    answer = aip_agents.RAW_ANSWER_HIDDEN if hidden else (run.answer or "")
    steps.append({"kind": "answer", "text": answer, "hidden": hidden,
                  "citations": [c.get("id") for c in (run.policy_summary or {}).get("citations") or []
                                if isinstance(c, dict) and c.get("id")][:IDS_MAX] if is_model else []})

    gateway_view = None
    if gateway is not None:
        gateway_view = {"id": gateway.id, "status": gateway.status, "provider_id": gateway.provider_id,
                        "model_name": gateway.model_name, "stopped": gateway_output.get("stopped"),
                        "created_at": gateway.created_at, "completed_at": gateway.completed_at,
                        "error": (gateway.error or "")[:ERROR_MAX_CHARS] or None}
    wall_seconds = None
    if gateway is not None and gateway.completed_at is not None:
        wall_seconds = max(0, gateway.completed_at - gateway.created_at)
    wall_ms = gateway_output.get("duration_ms") if isinstance(gateway_output.get("duration_ms"), (int, float)) else None
    totals = {
        "rounds": len(round_entries) if round_entries else (model.get("rounds") or 0 if is_model else 0),
        "tool_calls": executed,
        "skipped_tool_calls": skipped,
        "errors": len(errors),
        "proposals": len(proposals),
        "tokens": _tokens(gateway.usage) if gateway is not None else None,
        "model_time_ms": model_ms if have_round_times else None,
        "tool_time_ms": tool_ms,
        "wall_time_ms": wall_ms,
        "wall_time_seconds": wall_seconds,
        "stopped": stopped,
    }
    for number, step in enumerate(steps, start=1):
        step["seq"] = number
    return {
        "run_id": run.id,
        "project_id": run.project_id,
        "agent_id": run.agent_id,
        "agent_version": getattr(run, "agent_version", None),
        "mode": request["mode"],
        "created_at": run.created_at,
        "request": request,
        "steps": steps,
        "proposals": [_proposal_view(item, hidden) for item in proposals],
        "answer": answer,
        "errors": errors,
        "totals": totals,
        "gateway_run_id": model.get("gateway_run_id") if is_model else None,
        "gateway_run": gateway_view,
        "hidden": hidden,
        "policy_decision": (run.policy_summary or {}).get("decision"),
    }


@router.get("/aip/agents/runs/{run_id}/trace")
def get_agent_run_trace(run_id: str, principal: Principal = Depends(require_permission("view")),
                        db: Session = Depends(get_db)):
    """One agent run as an ordered trace: request, model rounds, tool calls, proposals, answer,
    errors and totals, with the gateway run it made."""
    return build_trace(db, principal, _run_for(db, principal, run_id))


@router.get("/aip/agents/{agent_id}/runs/summary")
def list_agent_run_summaries(agent_id: str, limit: int = Query(50, ge=1, le=SUMMARY_LIST_MAX),
                             principal: Principal = Depends(require_permission("view")),
                             db: Session = Depends(get_db)):
    """An agent's recent runs, newest first, as one line each (no rows, answers or retrieval)."""
    agent = aip_agents._agent_for(db, agent_id, principal, "view")
    Run = aip_agents.AgentToolRun
    rows = (db.query(Run.id, Run.prompt, Run.created_at, Run.tool_calls, Run.proposed_actions, Run.policy_summary,
                     Run.agent_version)
            .filter(Run.agent_id == agent.id, Run.project_id == agent.project_id)
            .order_by(Run.created_at.desc(), Run.id.desc()).limit(limit).all())
    # Whether the reader would find the run's answer and tool arguments hidden in its trace.
    cleared = property_masking.can_view_sensitive(semantic_scope.effective_principal(principal))
    runs = []
    for run_id, prompt, created_at, tool_calls, proposed, policy, version in rows:
        calls = [call for call in tool_calls or [] if isinstance(call, dict)]
        model = (policy or {}).get("model") if isinstance(policy, dict) else None
        model = model if isinstance(model, dict) else {}
        prompt = prompt or ""
        runs.append({
            "run_id": run_id,
            "agent_version": version,
            "prompt_preview": prompt[:PREVIEW_CHARS] + ("…" if len(prompt) > PREVIEW_CHARS else ""),
            "created_at": created_at,
            "mode": "model" if model else "keyword",
            "model_name": model.get("model_name"),
            "rounds": model.get("rounds"),
            "tool_call_count": sum(1 for call in calls if not _skipped(call)),
            "proposal_count": len(proposed or []),
            "error": any(_is_error(call) for call in calls) or (model.get("stopped") not in (None, "answered")),
            "decision": (policy or {}).get("decision") if isinstance(policy, dict) else None,
            "sensitive_context": model.get("sensitive_context", "none") if model else "none",
            "answer_hidden": model.get("sensitive_context") == "raw" and not cleared,
            "gateway_run_id": model.get("gateway_run_id"),
        })
    return {"agent_id": agent.id, "project_id": agent.project_id, "runs": runs}


# ---------------------------------------------------------------------------
# Save as eval case
# ---------------------------------------------------------------------------
class CaseExpect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tools: bool = True
    proposed_action: bool = True
    tool_args: bool = False
    answer_contains: List[str] = Field(default_factory=list, max_length=20)


class SaveEvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite_id: str = Field(min_length=1, max_length=200)
    case_id: Optional[str] = Field(default=None, min_length=1, max_length=200)
    expect: CaseExpect = Field(default_factory=CaseExpect)


def _has_mask(value: Any) -> bool:
    if isinstance(value, str):
        return property_masking.MASK_VALUE in value
    if isinstance(value, dict):
        return any(_has_mask(key) or _has_mask(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_has_mask(item) for item in value)
    return False


def _refuse(message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message, **extra})


def build_case(db: Session, principal: Principal, run: aip_agents.AgentToolRun, case_id: str,
               expect: CaseExpect) -> Dict[str, Any]:
    """A model-mode case from what the caller reads of the run; 422 if any part reads masked."""
    from . import ontology_tools

    if not _model(run):
        raise _refuse("only a model run can be saved as a case: a keyword run called the agent's own tools, "
                      "not the model tools a model-mode case checks")
    trace = build_trace(db, principal, run)
    masked: List[str] = []
    if _has_mask(run.prompt):
        masked.append("prompt")
    case: Dict[str, Any] = {"id": case_id, "prompt": run.prompt}
    # The earlier turns the model read (H4), so the case asks the same question in the same conversation.
    history = trace["request"].get("history") or []
    if history:
        # A `***` the model was shown is context, not an expectation, so it stays; words hidden from
        # this reader cannot be copied.
        if any(item.get("content") == aip_agents.HISTORY_HIDDEN for item in history):
            masked.append("history")
        case["history"] = [{"role": item.get("role"), "content": item.get("content")} for item in history]
    calls = [step for step in trace["steps"] if step["kind"] == "tool_call" and not step["is_error"]]
    if expect.tools:
        names: List[str] = []
        for step in calls:
            if step["name"] in ontology_tools.TOOL_NAMES and step["name"] not in names:
                names.append(step["name"])
        if names:
            case["expect_tools"] = names
    if expect.tool_args:
        specs = [{"tool": step["name"], "args": step["arguments"]} for step in calls
                 if step["name"] in ontology_tools.TOOL_NAMES and step["name"] != "propose_action"]
        if any(not isinstance(spec["args"], dict) or _has_mask(spec["args"]) for spec in specs):
            masked.append("tool arguments")
        if specs:
            case["expect_tool_args"] = specs
    if expect.proposed_action and trace["proposals"]:
        specs = [{"action_type_id": item["action_type_id"], "parameters": item["parameters"]}
                 for item in trace["proposals"]]
        if any(not isinstance(spec["parameters"], dict) or _has_mask(spec["parameters"]) for spec in specs):
            masked.append("proposal parameters")
        case["expect_proposed_action"] = specs if len(specs) > 1 else specs[0]
    phrases = [phrase for phrase in expect.answer_contains if phrase.strip()]
    if phrases:
        case["expect_answer_contains"] = phrases
    case["citations_from_tools"] = True
    case["source_run_id"] = run.id
    if masked:
        raise _refuse("the run reads masked values (***) in its " + ", ".join(masked)
                      + "; a case built from them would expect ***", masked=masked)
    return case


@router.post("/aip/agents/runs/{run_id}/eval-case", status_code=201)
def save_run_as_eval_case(run_id: str, body: SaveEvalCase, principal: Principal = Depends(require_permission("edit")),
                          db: Session = Depends(get_db)):
    """Append a model-mode case built from this run to an eval suite of the run's project and agent."""
    principal = semantic_scope.effective_principal(principal)
    run = _run_for(db, principal, run_id)
    suite = aip_eval_runs._suite_for(db, principal, body.suite_id)
    if suite.project_id != run.project_id:
        raise HTTPException(status_code=409, detail="The suite belongs to another project than the run")
    if suite.target_agent_id != run.agent_id:
        raise HTTPException(status_code=409, detail="The suite targets another agent than the run's")
    semantic_scope.assert_project(db, principal, suite.project_id, "edit")
    criteria = suite.criteria if isinstance(suite.criteria, dict) else {}
    if criteria.get("mode", "keyword") != "model":
        raise _refuse("a run is saved as a case of a model-mode suite (criteria.mode 'model'); "
                      "a keyword suite scores the keyword planner, not the run's model")
    cases = [case for case in suite.cases or []]
    taken = {aip_eval_runs._case_id(case, index) for index, case in enumerate(cases) if isinstance(case, dict)}
    case_id = body.case_id or f"run-{run.id[:12]}"
    if case_id in taken:
        raise HTTPException(status_code=409, detail={"message": f"case '{case_id}' already exists in the suite",
                                                     "case_id": case_id})
    case = build_case(db, principal, run, case_id, body.expect)
    updated = cases + [case]
    aip_eval_runs.settings(criteria, updated)  # the case is valid, and the run cap still holds
    suite.cases = updated
    suite.updated_at = int(time.time())
    create_audit_log(db, actor=principal.id, event_type="eval.suite.case_added", subject_type="eval_suite",
                     subject_id=suite.id, payload={"project_id": suite.project_id, "case_id": case_id,
                                                   "source_run_id": run.id, "case_count": len(updated)})
    db.commit()
    return {"suite_id": suite.id, "project_id": suite.project_id, "case": case, "case_count": len(updated)}

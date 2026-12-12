"""User-written templates fill names and keys, and nothing else.

Logic blocks, action mutations, Slate `format` steps, Notepad documents and templates, and eval
graders filled a user-written template with `str.format`. A template could then walk from a
value into Python's objects (`{x.__class__.__mro__}` printed the class tree), and a format width
such as `{x:>99999999}` built a string that size in the request. Templates now go through
`templating.fill`, which follows only a name, a `[key]` or an `[index]`, and refuses widths
over 1000. Ordinary templates (`{name}`, `{price:.2f}`, `{row[id]}`) fill as before. The
attribute and width cases below failed before the change.

Run from the repository root:  python oms/test_template_safety.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'template_safety.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import aip_evals, ontology_core, runtime, slate_runtime  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0
WIDE = "{x:>5000000}"
WALK = "{x.__class__.__mro__}"


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def refused(call, label):
    try:
        result = call()
    except (KeyError, IndexError, ValueError):
        check(True, label)
        return
    check(False, label, str(result)[:200])


# --- ordinary templates fill as before -------------------------------------------------
values = {"name": "Ana", "price": 3.14159, "row": {"id": "r1"}, "items": ["a", "b"], "_private": "ok"}
check(runtime.resolve_value({"template": "Hi {name}"}, values) == "Hi Ana", "a name fills")
check(runtime.resolve_value({"template": "{price:.2f}"}, values) == "3.14", "a format spec fills")
check(runtime.resolve_value({"template": "{row[id]}/{items[1]}"}, values) == "r1/b", "a key and an index fill")
check(runtime.resolve_value({"template": "{name!r} {_private}"}, values) == "'Ana' ok", "a conversion fills")
check(runtime.resolve_value({"template": "{name:>12}"}, values) == "         Ana", "a modest width fills")
refused(lambda: runtime.resolve_value({"template": "{missing}"}, values), "a missing name still raises KeyError")

# --- what a template may no longer do ----------------------------------------------------
refused(lambda: runtime.resolve_value({"template": WALK}, {"x": "a"}), "Logic: an attribute walk is refused")
refused(lambda: runtime.resolve_value({"template": WIDE}, {"x": "a"}), "Logic: a huge width is refused")
refused(lambda: runtime.resolve_value({"template": "{row.id}"}, values), "Logic: attribute access on a dict is refused")
refused(lambda: runtime.resolve_value({"template": "{x:{w}}"}, {"x": "a", "w": "9999999"}),
        "Logic: a nested huge width is refused")

llm = runtime._deterministic_llm({"mode": "template", "template": WALK}, {"x": "a"})
check(llm["response"] == WALK, "Logic 'Use LLM' template mode leaves an attribute walk unfilled", llm)

check(ontology_core._resolve({"template": WALK}, {"x": "a"}) == WALK, "an action mutation leaves a walk unfilled")
check(ontology_core._resolve({"template": "{x}!"}, {"x": "a"}) == "a!", "an action mutation still fills a name")

check(slate_runtime._eval_function({"op": "format", "template": WIDE, "inputs": {"x": {"value": "a"}}}, {}) == WIDE,
      "a Slate format step leaves a huge width unfilled")
check(aip_evals._format_actual(WALK, {"x": "a"}) == WALK, "an eval grader leaves a walk unfilled")
check(aip_evals._format_actual("{x}", {"x": "a"}) == "a", "an eval grader still fills a name")

# --- Notepad, through the API ------------------------------------------------------------
doc = client.post("/notepad/documents", json={"title": "Template test", "blocks": [
    {"type": "text", "content": "Hello {who}"},
    {"type": "text", "content": WALK},
    {"type": "text", "content": WIDE},
]})
check(doc.status_code == 201, "a Notepad document is created", doc.text[:300])
rendered = client.post(f"/notepad/documents/{doc.json()['id']}/render-full",
                       json={"context": {"who": "team", "x": "a"}})
check(rendered.status_code == 200, "the document renders", rendered.text[:300])
contents = [block.get("content") for block in rendered.json()["blocks"] if block.get("type") == "text"]
check(contents[0] == "Hello team", "an ordinary Notepad template fills", contents)
check(contents[1] == WALK, "a Notepad attribute walk is left as written", contents[1][:200])
check(contents[2] == WIDE, "a Notepad huge width is left as written", len(contents[2]))

print(f"template safety verified: {passed} checks passed")

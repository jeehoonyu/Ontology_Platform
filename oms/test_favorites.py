"""Favorites are kept for the signed-in principal (GOAL_HOME H13a).

A favorite has to survive a reload and a second browser, so the server keeps it for the principal
(decision T), in `platform_favorites`: one row per principal, kind and target, in the order starred.
`GET /ui-state/favorites` lists the caller's, and `PUT /ui-state/favorites {kind, id, starred}` stars
or unstars one, idempotently, and answers the list. An app of the registry is the only kind so far
(decision FH), so the registry bounds the read: only apps it lists are asked for, and one gone from it
is left out and kept. A viewer may star (decision FI); no one sees another's.

Each claim below was run once failing with the part it defends taken away.
"""
import os
import re
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'favorites.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ.pop("LOCAL_AUTH_USER", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import production_auth, workspace_routes  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.platform_core import PrincipalFavorite  # noqa: E402
from request_cost import counting, summarize  # noqa: E402

client = TestClient(app)
passed = 0
PATH = "/ui-state/favorites"


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def answer(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


def run(method="get", expected=200, **kwargs):
    """The answer, and every statement the request ran."""
    with counting(engine) as statements:
        response = getattr(client, method)(PATH, **kwargs)
    return answer(response, f"{method.upper()} {PATH} {kwargs.get('json', '')}", expected), list(statements)


def star(target, starred=True, expected=200, **extra):
    return run("put", expected, json={"kind": "app", "id": target, "starred": starred, **extra})[0]


def listed(page=None):
    page = page if page is not None else run()[0]
    return [row["id"] for row in page["favorites"]]


def on(statements):
    return [statement for statement in statements if re.search(r"\bFROM platform_favorites\b", statement)]


def stored(principal_id):
    with SessionLocal() as db:
        return db.query(PrincipalFavorite).filter(PrincipalFavorite.principal_id == principal_id).count()


P = production_auth.Principal
admin = P("h13-admin", "Admin", None, ["administrator"], ["*"], project_ids=["*"])
alpha_viewer = P("h13-alpha", "Alpha viewer", None, ["viewer"], ["view"], project_ids=["alpha"])
beta_viewer = P("h13-beta", "Beta viewer", None, ["viewer"], ["view"], project_ids=["beta"])
APPS = sorted(workspace_routes.APPS)

# --- W2. Each favorite is an app of the registry, with its link; none at first --------------------------
use(admin)
empty, statements = run()
check(empty == {"count": 0, "favorites": []}, f"a principal with no favorites got {empty}")
page = star("graph")
check(page == {"count": 1, "favorites": [{"kind": "app", "id": "graph", "app_url": "/workspace/graph"}]},
      f"a starred app answers {page}, not its kind, id and link")
check(run()[0] == page, "the PUT's answer is not the list a GET answers next")

# --- W3. Refusals ---------------------------------------------------------------------------------------
for body, why in (({"kind": "dataset", "id": "d1", "starred": True}, "a kind favorites do not name"),
                  ({"kind": "app", "id": "", "starred": True}, "an empty id"),
                  ({"kind": "app", "id": "x" * 257, "starred": True}, "a 257-character id"),
                  ({"kind": "app", "id": "map"}, "no starred")):
    answer(client.put(PATH, json=body), why, 422)
answer(client.put(PATH, content="graph", headers={"content-type": "text/plain"}), "a text body", 422)
for target in ("home", "search", "files", "applications", "nope"):
    refused = client.put(PATH, json={"kind": "app", "id": target, "starred": True})
    check(refused.status_code == 404 and refused.json().get("detail") == f"No app '{target}' to favorite",
          f"{target!r} was starred as an app, or refused in other words: {refused.status_code} {refused.text[:200]}")
check(listed() == ["graph"], f"a refused star changed the list: {listed()}")

# --- W4. Idempotent -------------------------------------------------------------------------------------
star("map")
star("graph")
check(stored("h13-admin") == 2, f"after starring map, graph and graph again the principal holds {stored('h13-admin')} rows, not two")
check(listed() == ["graph", "map"], f"a second star moved the favorite: {listed()}")
star("aip", starred=False)
star("aip", starred=False)
check(listed() == ["graph", "map"], "unstarring what was never starred changed the list")
star("map", starred=False)
with SessionLocal() as db:
    db.add(PrincipalFavorite(principal_id="h13-admin", kind="app", target_id="graph"))
    try:
        db.commit()
        duplicate = False
    except IntegrityError:
        db.rollback()
        duplicate = True
check(duplicate, "two rows for one principal's one target: the unique constraint is gone")
star("graph", starred=False)
star("graph", starred=False)
check(listed() == [], "unstarring twice left the favorite")

# --- W5. In the order starred ---------------------------------------------------------------------------
use(alpha_viewer)
for target in ("graph", "aip", "map"):
    star(target)
check(listed() == ["graph", "aip", "map"], f"the favorites are not in the order starred: {listed()}")
star("aip", starred=False)
star("aip")
check(listed() == ["graph", "map", "aip"], f"a re-starred favorite is not last: {listed()}")

# --- W6. Each principal's own ---------------------------------------------------------------------------
use(beta_viewer)
check(listed() == [], f"beta's viewer sees alpha's viewer's favorites: {listed()}")
star("graph", starred=False)
star("ops", principal_id="h13-alpha")
check(listed() == ["ops"], f"a star naming another principal did not star for the caller: {listed()}")
use(alpha_viewer)
check(listed() == ["graph", "map", "aip"], f"beta's viewer changed alpha's viewer's favorites: {listed()}")

# --- W1. Bounded by the registry: one statement, with a LIMIT; an app gone from it left out and kept ------
use(admin)
# Stored first, so a read that asked for every row would list it, and its LIMIT would cut a real one.
with SessionLocal() as db:
    db.add(PrincipalFavorite(principal_id="h13-admin", kind="app", target_id="retired-app"))
    db.commit()
for target in APPS:
    star(target)
page, statements = run()
check(listed(page) == APPS, f"the favorites are not every app starred, in order: {listed(page)}")
check("retired-app" not in listed(page), "a favorite of an app gone from the registry is listed: a dead link")
reads = on(statements)
check(len(reads) == 1, f"the favorites read ran {len(reads)} statements")
check(re.search(r"\bLIMIT\b", reads[0]), "the favorites read has no LIMIT")
check(stored("h13-admin") == len(APPS) + 1, "an app gone from the registry lost its favorite: it is kept")

# --- W8. Cost: the same statements for one favorite and for every app -------------------------------------
use(beta_viewer)
_, one = run()
use(admin)
_, every = run()
check(len(one) == len(every), f"the page's statements grow with its favorites: {len(one)} vs {len(every)}")
check(summarize(every)["worst_repeat"] == 0, f"the favorites read repeats a statement: {summarize(every)}")
# Stars that store a row: one beside every other app, and one beside one other.
star("graph", starred=False)
_, write_every = run("put", json={"kind": "app", "id": "graph", "starred": True})
use(beta_viewer)
_, write_one = run("put", json={"kind": "app", "id": "map", "starred": True})
for statements in (write_every, write_one):
    check(any(re.match(r"\s*INSERT INTO platform_favorites", statement) for statement in statements), "the measured star stored no row")
check(len(write_every) == len(write_one), f"a star's statements grow with the favorites: {len(write_every)} vs {len(write_one)}")

# --- W9. Local mode is one principal: every browser on a local install shares its favorites --------------
app.dependency_overrides.clear()
first, second = TestClient(app), TestClient(app)
answer(first.put(PATH, json={"kind": "app", "id": "ops", "starred": True}), "local-admin stars ops")
check([row["id"] for row in answer(second.get(PATH), "a second local browser")["favorites"]] == ["ops"],
      "a second browser of the local principal does not see its favorite")
os.environ["LOCAL_AUTH_USER"] = "h13-other"
try:
    check(answer(second.get(PATH), "another local user")["count"] == 0, "another local user sees local-admin's favorites")
finally:
    os.environ.pop("LOCAL_AUTH_USER", None)

# --- W10. The middleware lets a viewer star at this exact path, never a longer one ----------------------
for path, expected in (("/ui-state/favorites", "view"), ("/api/v1/ui-state/favorites", "view"),
                       ("/ui-state/favoritesx", "edit"), ("/ui-state/favorites/graph", "edit")):
    got = production_auth._permission_for_request("PUT", path)
    check(got == expected, f"a viewer cannot star at PUT {path}: the middleware asks {got!r}" if expected == "view"
          else f"a prefix rule lets PUT {path} through with {got!r}")

print(f"Favorites verified: {passed} assertions passed (principal-scoped, in the order starred, bounded by the registry, "
      f"idempotent, refused by name).")

"""One app registry (GOAL_FOUNDATIONS A9).

`frontend/src/apps.json` lists the workspace apps. The sidebar, the command palette
and the client's view check read it, and nothing else in the client lists the apps.
The server's view list is a constant (the production image ships `frontend/dist`,
not the registry's source), and this holds it to the registry's ids plus the legacy
UI's own views. App.tsx's screen switch must cover the same ids: a registry entry
with no screen would fall through to a blank workspace.

Before A9 there were three hand-written lists that disagreed: `CORE_VIEWS` and
`NAV_ITEMS` in App.tsx, and the server's inline set of 27.

GOAL_HOME H6a gave each app what the launcher and the sidebar group by: a category from
the registry's own list, and an icon that `frontend/src/lib/apps.ts` maps to a lucide
component. `create`, where present, is the href that asks an app to create something.

GOAL_HOME H3 and H4 added shell views, pages the shell draws that are not launcher apps: the
search page, and Home, which bare /workspace opens (decision Z). Home's apps grid counts from the
registry, and Command Center, which its Get started opens, is not among its first eight.
"""
import json
import os
import re
import tempfile
import urllib.parse
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'registry.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from app.main import WORKSPACE_VIEWS  # noqa: E402
from app.workspace_routes import APPS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend" / "src"
checks = 0


def check(condition, message):
    global checks
    assert condition, message
    checks += 1


registry = json.loads((SRC / "apps.json").read_text(encoding="utf-8"))
route_table = json.loads((SRC / "routes.json").read_text(encoding="utf-8"))
ids = [app["id"] for app in registry["apps"]]
legacy = registry["legacy_only"]
# Pages the shell draws that are not launcher apps (GOAL_HOME H3).
views = [view["id"] for view in registry.get("views", [])]
check(len(ids) == len(set(ids)), f"an app is listed twice: {sorted(i for i in ids if ids.count(i) > 1)}")
check(not set(ids) & set(legacy), f"a view is both an app and legacy-only: {sorted(set(ids) & set(legacy))}")
for view in registry.get("views", []):
    check(all(isinstance(view.get(key), str) and view[key] for key in ("id", "label")), f"a shell view needs an id and a label: {view}")
check(not set(views) & (set(ids) | set(legacy)),
      f"a shell view is also an app or legacy-only: {sorted(set(views) & (set(ids) | set(legacy)))}")
check("search" in views and "search" not in ids, "search is a shell view, not a launcher app (decision CM)")
check("home" in views and "home" not in ids and "home" not in legacy,
      "home is a shell view, not a launcher app or a legacy-only view (decisions Z and CV)")
for app in registry["apps"]:
    check(all(isinstance(app.get(key), str) and app[key] for key in ("id", "label", "description")),
          f"an app needs an id, a label and a description: {app}")

categories = registry["categories"]
category_ids = [category["id"] for category in categories]
check(len(category_ids) == len(set(category_ids)), f"a category is listed twice: {category_ids}")
for category in categories:
    check(all(isinstance(category.get(key), str) and category[key] for key in ("id", "label")),
          f"a category needs an id and a label: {category}")
apps_ts = (SRC / "lib" / "apps.ts").read_text(encoding="utf-8")
icon_map = re.search(r"APP_ICONS: Record<string, LucideIcon> = \{([^}]*)\}", apps_ts)
check(icon_map is not None, "lib/apps.ts maps icon names to components in APP_ICONS")
# The map's keys: each line is `Name,` or `Name: Alias,` (an alias where the name is taken,
# as lucide's Map is by the built-in Map).
icons = set(re.findall(r"^\s*([A-Za-z0-9]+)\s*[:,]", icon_map.group(1), re.MULTILINE))
for app in registry["apps"]:
    check(app.get("category") in category_ids,
          f"{app['id']} names no category the registry lists: {app.get('category')!r}")
    check(app.get("icon") in icons, f"{app['id']}'s icon {app.get('icon')!r} is not one lib/apps.ts maps")
    if "create" in app:
        # A create intent is its own view with a query the view reads: navigate keeps only the params
        # routes.json declares, so any other query would arrive as plain Open (GOAL_HOME H6).
        # It stays on this site, and each value is one navigate keeps: not empty, and not the default.
        created = urllib.parse.urlsplit(app["create"]) if isinstance(app["create"], str) else None
        route = route_table["views"].get(app["id"], {})
        declared, defaults = set(route.get("params", [])), route.get("defaults", {})
        pairs = urllib.parse.parse_qsl(created.query, keep_blank_values=True) if created else []
        kept = {name for name, value in pairs if name in declared and value and value != defaults.get(name)}
        check(created is not None and not created.scheme and not created.netloc and created.path == f"/workspace/{app['id']}"
              and pairs and kept == {name for name, _ in pairs},
              f"{app['id']}'s create intent does not name params routes.json declares for its view, with values navigate keeps: "
              f"{app['create']!r} asks {sorted(name for name, _ in pairs)}, the view declares {sorted(declared)}")
held = {app["category"] for app in registry["apps"]}
check(set(category_ids) == held, f"a category holds no app: {sorted(set(category_ids) - held)}")
by_id = {app["id"]: app for app in registry["apps"]}
# Decision Z: Home replaces Command Center as the default route, and Command Center moves
# under Support. Validation is a developer and QA page, outside the product categories.
check(by_id["command-center"]["category"] == "support", "Command Center belongs under Support (decision Z)")
check(by_id["validation"]["category"] == "developer", "Validation belongs with the developer tools")

# GOAL_HOME H7: the APPLICATIONS section shows the current app, then these, until favorites
# (H13) replace them. A short list, so the sidebar keeps its eleven rows and a section; never
# Ontology Manager, which has its own row; and read through lib/apps.ts by the sidebar, so the
# registry is the only place they are named.
default_apps = registry["default_apps"]
check(isinstance(default_apps, list) and 1 <= len(default_apps) <= 3, f"default_apps: one to three app ids, not {default_apps!r}")
check(len(default_apps) == len(set(default_apps)), f"a default app is listed twice: {default_apps}")
for app_id in default_apps:
    check(app_id in by_id, f"default {app_id!r} is not an app")
check("ontology" not in default_apps, "Ontology Manager has its own sidebar row (H7), so it is not a default")
check("registry.default_apps" in apps_ts, "lib/apps.ts reads the registry's default_apps")
sidebar_tsx = (SRC / "components" / "shell" / "Sidebar.tsx").read_text(encoding="utf-8")
check("DEFAULT_APPS" in sidebar_tsx and not any(f'"{app_id}"' in sidebar_tsx for app_id in default_apps),
      "the sidebar names the default apps itself instead of reading DEFAULT_APPS")
# The section's apps are the person's favorites (GOAL_HOME H13), read through the one store, else the
# defaults: the sidebar names no app but the views its fixed rows open.
row_views = set(re.findall(r'"([^"]+)"', re.search(r"ROW_VIEWS = new Set\(\[([^\]]*)\]\)", apps_ts).group(1)))
sidebar_bare = re.sub(r"/\*.*?\*/|//[^\n]*", "", sidebar_tsx, flags=re.S)
named_in_sidebar = sorted(app_id for app_id in ids if f'"{app_id}"' in sidebar_bare and app_id not in row_views)
check('from "./Favorites"' in sidebar_bare and "useFavorites(" in sidebar_bare and "loadFavorites(" in sidebar_bare,
      "the sidebar does not read favorites through components/shell/Favorites.tsx")
check(not named_in_sidebar, f"the sidebar names apps itself: {named_in_sidebar}")

served = set(ids) | set(views) | set(legacy)
# What a person can star is the registry's apps, one list the server serves from (GOAL_HOME H13a).
check(APPS == set(ids), f"the server's APPS is not the registry's apps: {sorted(APPS ^ set(ids))}")
check(WORKSPACE_VIEWS == served,
      f"the server's view list is not the registry's: serves {sorted(WORKSPACE_VIEWS - served)} it does not list, "
      f"and lacks {sorted(served - WORKSPACE_VIEWS)}")

app_tsx = (SRC / "App.tsx").read_text(encoding="utf-8")
check('from "./lib/apps"' in app_tsx and 'from "../apps.json"' in apps_ts,
      "App.tsx reads the registry, through lib/apps.ts")
screens = set(re.findall(r'\{view === "([a-z-]+)" &&', app_tsx))
check(screens == set(ids) | set(views),
      f"App.tsx's screen switch is not the registry: screens {sorted(screens - set(ids) - set(views))} it does not list, "
      f"and no screen for {sorted((set(ids) | set(views)) - screens)}")

# Home (GOAL_HOME H4): its apps grid reads the registry, says how many it holds in the cut's own
# words, and names no app. Get started opened Command Center until the walkthrough (H12), so Home
# named it and the registry kept it out of the first eight (decision DB); it opens the walkthrough
# now, so Home names no app at all and the first eight are the registry's, whatever they are.
home_tsx = (SRC / "workspaces" / "Home.tsx").read_text(encoding="utf-8")
check('from "../lib/apps"' in home_tsx and re.search(r"\{shownApps\.length\} of \{APPS\.length\}", home_tsx)
      and not re.search(r"\bof \d+", home_tsx),
      "Home's apps note does not count the registry: it must say {shownApps.length} of {APPS.length}")
named_in_home = sorted(app_id for app_id in ids if f'"{app_id}"' in home_tsx)
check(not named_in_home, f"Home names apps itself: {named_in_home}")

# The walkthrough (GOAL_HOME H12): what a step offers is the server's run, href and reason, so the
# panel branches on none of the server's step ids.
panel_tsx = (SRC / "components" / "shell" / "WalkthroughPanel.tsx").read_text(encoding="utf-8")
STEP_IDS = ("bootstrap", "import", "ontology", "pipeline", "triage", "approval", "action", "report")
named_steps = sorted(step for step in STEP_IDS if f'"{step}"' in panel_tsx or f"'{step}'" in panel_tsx)
check(not named_steps, f"the panel branches on the server's step ids: {named_steps}")

# The launcher (GOAL_HOME H6): every count from the registry through lib/apps.ts, no app named, Create
# new only under the entry's own create, and the launcher App's overlay, opened by the sidebar's row.
launcher_tsx = (SRC / "components" / "shell" / "Launcher.tsx").read_text(encoding="utf-8")
sidebar_tsx = (SRC / "components" / "shell" / "Sidebar.tsx").read_text(encoding="utf-8")
check('from "../../lib/apps"' in launcher_tsx and "appsMatching(" in launcher_tsx and "matches.length" in launcher_tsx
      and not re.search(r"All apps\s*\d|>\s*\d+\s*<", launcher_tsx),
      "the launcher's counts are not the registry's: it must count appsMatching's apps, never a literal")
named_in_launcher = sorted(app_id for app_id in ids if f'"{app_id}"' in launcher_tsx)
check(not named_in_launcher, f"the launcher names apps itself: {named_in_launcher}")
check(re.search(r"const create = current\?\.create;.*?\{create \? \(\s*<a\b(?:(?!</a>).)*?\bhref=\{create\}", launcher_tsx, re.S),
      "the launcher's Create new is not drawn only under the entry's create, linked to it")
sidebar_code = re.sub(r"/\*.*?\*/|//[^\n]*", "", sidebar_tsx, flags=re.S)
check("<Launcher onClose={closeOverlay}" in app_tsx and 'openOverlay("launcher")' in app_tsx
      and "onApplications" in sidebar_code and "Launcher" not in sidebar_code,
      "the launcher is not App's overlay, opened by the sidebar's Applications row")

# Nothing else in the client lists the apps: no second literal of ten or more view ids.
for path in sorted(SRC.rglob("*.ts*")):
    text = path.read_text(encoding="utf-8", errors="replace")
    for literal in re.findall(r"\[([^\[\]]{200,})\]", text):
        named = {name for name in re.findall(r'"([a-z-]+)"', literal) if name in set(ids)}
        check(len(named) < 10, f"{path.relative_to(ROOT)} lists {len(named)} apps by hand: {sorted(named)[:6]}")

print(f"Workspace registry verified: {checks} assertions passed ({len(ids)} apps, {len(legacy)} legacy-only views).")

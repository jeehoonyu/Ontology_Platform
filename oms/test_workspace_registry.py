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
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'registry.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from app.main import WORKSPACE_VIEWS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend" / "src"
checks = 0


def check(condition, message):
    global checks
    assert condition, message
    checks += 1


registry = json.loads((SRC / "apps.json").read_text(encoding="utf-8"))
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
        check(isinstance(app["create"], str) and app["create"].startswith(f"/workspace/{app['id']}"),
              f"{app['id']}'s create intent is not a href into its own view: {app['create']!r}")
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

served = set(ids) | set(views) | set(legacy)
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
# words, and names no app but Command Center, whose Get started it is; and the registry lists
# Command Center after Home's first eight, so the grid does not repeat Get started.
home_tsx = (SRC / "workspaces" / "Home.tsx").read_text(encoding="utf-8")
check('from "../lib/apps"' in home_tsx and re.search(r"\{shownApps\.length\} of \{APPS\.length\}", home_tsx)
      and not re.search(r"\bof \d+", home_tsx),
      "Home's apps note does not count the registry: it must say {shownApps.length} of {APPS.length}")
named_in_home = sorted(app_id for app_id in ids if f'"{app_id}"' in home_tsx and app_id != "command-center")
check(not named_in_home, f"Home names apps itself: {named_in_home}")
home_shown = int(re.search(r"const APPS_SHOWN = (\d+);", home_tsx).group(1))
check("command-center" not in ids[:home_shown],
      f"Command Center is among Home's first {home_shown} apps, repeating Get started: {ids[:home_shown]}")

# Nothing else in the client lists the apps: no second literal of ten or more view ids.
for path in sorted(SRC.rglob("*.ts*")):
    text = path.read_text(encoding="utf-8", errors="replace")
    for literal in re.findall(r"\[([^\[\]]{200,})\]", text):
        named = {name for name in re.findall(r'"([a-z-]+)"', literal) if name in set(ids)}
        check(len(named) < 10, f"{path.relative_to(ROOT)} lists {len(named)} apps by hand: {sorted(named)[:6]}")

print(f"Workspace registry verified: {checks} assertions passed ({len(ids)} apps, {len(legacy)} legacy-only views).")

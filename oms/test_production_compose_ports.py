"""In the production model only Caddy publishes a port; the API and Postgres answer inside it.

`docker-compose.production.yml` said `ports: []` for oms-api and postgres, meaning to publish
nothing. Compose appends `ports` across `-f` files, so the base file's `8000:8000` and
`5432:5432` survived the merge: the API answered on every host interface past Caddy's TLS and
headers, and Postgres did too. The overlay now says `ports: !reset []`.

Two readings hold it. The file model applies Compose's merge rule to the two files; the
rendered model asks `docker compose config` itself, when docker is installed. Services behind
a profile (the demo identity provider, the CDC and object-storage stacks, the connector test
sources) start only when that profile is asked for, and are named, not held, here.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import compose_files

ROOT = Path(__file__).resolve().parents[1]
BASE, PRODUCTION = ROOT / "docker-compose.yml", ROOT / "docker-compose.production.yml"
PUBLIC = {"caddy": {"80", "443"}}
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def published(port) -> str:
    """The host side of a short-form or long-form port entry."""
    if isinstance(port, dict):
        return str(port.get("published") or "")
    parts = str(port).split(":")
    return parts[-2] if len(parts) >= 2 else ""


DOCKER = shutil.which("docker")


def render(*files: Path, cwd: Path) -> dict:
    rendered = subprocess.run(["docker", "compose", "-p", "composeportsprobe", *[arg for f in files for arg in ("-f", str(f))],
                               "config", "--no-interpolate", "--format", "json"],
                              cwd=cwd, capture_output=True, text=True, timeout=120)
    check(rendered.returncode == 0, f"compose renders {[f.name for f in files]}", rendered.stderr[-400:])
    return json.loads(rendered.stdout)["services"]


# The merge rule the file model applies, on three small overlays, and Compose's own answer to each.
with tempfile.TemporaryDirectory() as tmp:
    probe_base = Path(tmp, "base.yml")
    probe_base.write_text('services:\n  app:\n    image: busybox\n    ports:\n      - "8000:8000"\n', encoding="utf-8")
    for overlay_ports, expected in (("[]", ["8000"]), ("!reset []", []),
                                    ('!reset\n      - "127.0.0.1:9000:8000"', []),
                                    ('!override\n      - "127.0.0.1:9000:8000"', ["9000"])):
        overlay = Path(tmp, "overlay.yml")
        overlay.write_text(f"services:\n  app:\n    ports: {overlay_ports}\n", encoding="utf-8")
        modelled = sorted(published(port) for port in compose_files.merged_ports(probe_base, overlay)["app"])
        check(modelled == expected, f"the file model merges `ports: {overlay_ports.splitlines()[0]}` as Compose does", modelled)
        if DOCKER:
            composed = sorted(str(port.get("published")) for port in render(probe_base, overlay, cwd=Path(tmp))["app"].get("ports") or [])
            check(composed == expected, f"Compose merges `ports: {overlay_ports.splitlines()[0]}` that way", composed)

# The file model.
ports = compose_files.merged_ports(BASE, PRODUCTION)
profiles = compose_files.merged_profiles(BASE, PRODUCTION)
always_on = sorted(name for name in ports if not profiles[name])
check({"oms-api", "postgres", "caddy"} <= set(always_on), "the always-on services are read from both files", always_on)
# What production itself adds behind a profile (workers, plugin execution, the pilot observer)
# is held too: none of it is meant to be reached from outside the host.
production_profiled = sorted(name for name, service in (compose_files.load(PRODUCTION).get("services") or {}).items()
                             if (service or {}).get("profiles") and name != "keycloak")
check({"oms-worker", "plugin-oci-daemon", "plugin-executor"} <= set(production_profiled),
      "production's own profiled services are read", production_profiled)
for name in always_on + production_profiled:
    hosts = {published(port) for port in ports[name]}
    check(hosts == PUBLIC.get(name, set()), f"{name} publishes {sorted(hosts) or 'nothing'} in the file model", ports[name])
check(compose_files.merged_ports(BASE)["oms-api"] and compose_files.merged_ports(BASE)["postgres"],
      "the development file still publishes the API and Postgres on its own")
named = sorted(name for name in ports if profiles[name] and ports[name])
print(f"  behind a profile, publishing when it is enabled: {', '.join(named)}")

# The rendered model, from Compose itself.
if DOCKER:
    every = render(BASE, PRODUCTION, cwd=ROOT)
    model = {name: service for name, service in every.items() if not service.get("profiles")}
    check(set(model) == set(always_on), "compose starts the same services the file model does",
          sorted(set(model) ^ set(always_on)))
    check(set(production_profiled) <= set(every), "compose renders production's profiled services too",
          sorted(set(production_profiled) - set(every)))
    for name in sorted(set(model) | set(production_profiled)):
        service = every[name]
        hosts = {str(port.get("published")) for port in service.get("ports") or []}
        check(hosts == PUBLIC.get(name, set()), f"{name} publishes {sorted(hosts) or 'nothing'} in the rendered model",
              service.get("ports"))
    print("  rendered model checked with docker compose config")
else:
    print("  docker is not installed; the rendered model was not checked")

print(f"Production compose ports verified: {passed} assertions passed")

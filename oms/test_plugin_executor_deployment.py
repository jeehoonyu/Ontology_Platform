"""Verify production plugin execution is isolated from the API container."""

import re
from pathlib import Path

import yaml

import compose_files


root = Path(__file__).resolve().parents[1]
compose = (root / "docker-compose.production.yml").read_text(encoding="utf-8")
dockerfile = (root / "oms" / "plugin-executor.Dockerfile").read_text(encoding="utf-8")
environment = (root / "deploy" / ".env.production.example").read_text(encoding="utf-8")
workflow = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

api_section, executor_section = compose.split("  plugin-executor:", 1)
assert "PLUGIN_EXECUTION_MODE: ${PLUGIN_EXECUTION_MODE:-worker}" in api_section
assert "/var/run/docker.sock" not in api_section
assert "DOCKER_HOST" not in api_section
assert 'profiles: ["plugin-execution"]' in executor_section
assert "PLUGIN_EXECUTOR_TOKEN" in executor_section
assert "PLUGIN_EGRESS_PROXY_IMAGE" in executor_section
assert "PLUGIN_EGRESS_TOKEN_SECRET" in executor_section
assert "PLUGIN_SANDBOX_NETWORK: ${PLUGIN_SANDBOX_NETWORK:-ontology-plugin-egress}" in executor_section
assert 'cap_drop: ["ALL"]' in executor_section
assert 'security_opt: ["no-new-privileges:true"]' in executor_section
assert "USER 10001:10001" in dockerfile
assert "docker:27-cli@sha256:" in dockerfile
assert "plugin_egress.py" in dockerfile
assert "PLUGIN_EXECUTION_MODE=worker" in environment
assert "execute-only-service-token" in environment
assert "Build isolated plugin executor image" in workflow
assert "Build governed plugin egress proxy image" in workflow
assert "Rehearse governed plugin egress" in workflow

# The plugin OCI daemon is privileged, so its API is root on the host. It used to
# listen on tcp://0.0.0.0:2375 with TLS off, open to anything on plugin_runtime and,
# at a bridge's gateway address, to the containers it runs. It now answers only on
# a unix socket in a volume that nothing but the executor also mounts.
services = compose_files.services(root / "docker-compose.production.yml")
daemon, executor = services["plugin-oci-daemon"], services["plugin-executor"]
socket_volume, socket_dir = "plugin_oci_socket", "/run/plugin-oci"
socket_url = f"unix://{socket_dir}/docker.sock"
configured = yaml.safe_dump(services)  # the parsed file, so the comment telling this history does not count
assert not re.search(r"\b237[56]\b|tls=false", configured), "the production compose still names a Docker TCP port"
# Starting with `dockerd` keeps the dind entrypoint from adding its own tcp listener.
assert daemon["command"][0] == "dockerd", daemon["command"]
hosts = [arg.split("=", 1)[1] for arg in daemon["command"] if arg.startswith("--host=")]
assert hosts == [socket_url], f"the daemon listens on {hosts}, not only {socket_url}"
executor_gid = re.search(r"^USER \d+:(\d+)$", dockerfile, re.MULTILINE).group(1)
assert f"--group={executor_gid}" in daemon["command"], "the socket's group is not the executor's GID"
assert not daemon.get("ports") and not daemon.get("expose"), "the daemon publishes or exposes a port"
assert f"--host={socket_url}" in daemon["healthcheck"]["test"], daemon["healthcheck"]
assert executor["environment"]["DOCKER_HOST"] == socket_url
assert f"{socket_volume}:{socket_dir}:ro" in executor["volumes"]
assert f"{socket_volume}:{socket_dir}" in daemon["volumes"]
mounting = sorted(name for name, service in services.items()
                  if any(str(volume).startswith(f"{socket_volume}:") for volume in service.get("volumes") or []))
assert mounting == ["plugin-executor", "plugin-oci-daemon"], f"the daemon socket is mounted by {mounting}"
# The executor reaches the daemon through the socket, so the daemon's network is its own.
joined = sorted(name for name, service in services.items() if "plugin_runtime" in (service.get("networks") or []))
assert joined == ["plugin-oci-daemon"], f"plugin_runtime is joined by {joined}"

print("Plugin executor deployment verified: worker mode, isolated OCI daemon on an executor-only "
      "unix socket with no TCP listener, no API socket, non-root image, and CI build contract.")

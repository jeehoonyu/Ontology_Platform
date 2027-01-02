"""Dependency-free CLI for published ontology registry contracts.

Examples:
  python oms/ontology_cli.py list --project default
  python oms/ontology_cli.py schema --entry ontology_registry_... --output ontology.schema.json
  python oms/ontology_cli.py sdk --entry ontology_registry_... --language typescript --output-dir generated
  python oms/ontology_cli.py export-rdf --package trading --version 1.0.0 --output trading.ttl
  python oms/ontology_cli.py import-rdf --package trading --version 1.1.0 --input model.ttl
  python oms/ontology_cli.py rdf-records --input data.ttl --output-dir records --id-prefix depot2:
  python oms/ontology_cli.py load-records --records-dir records --project depot2 --namespace lg2
  python oms/ontology_cli.py add-source --file ../rates/signals/rate_signal.json --project markets
  python oms/ontology_cli.py add-source --github octo/rates/signals/rate_signal.json --project markets
  python oms/ontology_cli.py watch --project markets
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List
from urllib import error, parse, request


class ServerUnreachable(RuntimeError):
    """The platform did not answer at all (as opposed to answering with an error)."""


def _call(base_url: str, path: str, token: str | None = None, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = request.Request(base_url.rstrip("/") + path, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Ontology API returned {exc.code}: {detail}") from exc
    except error.URLError as exc:
        raise ServerUnreachable(f"Cannot connect to Ontology Platform at {base_url}: {exc.reason}") from exc


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    temporary.replace(path)


def _safe_file_name(value: str) -> str:
    name = Path(value).name
    if not name or name != value or not re.match(r"^[A-Za-z0-9_.-]+$", name):
        raise RuntimeError(f"Registry returned an unsafe generated file name: {value!r}")
    return name


def _write_sdk_files(output_dir: Path, files: Dict[str, str]) -> list[str]:
    written = []
    for name, content in files.items():
        target = output_dir / _safe_file_name(name)
        _atomic_write(target, content)
        written.append(str(target.resolve()))
    return written


_LOAD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _load_records(args: argparse.Namespace) -> Dict[str, Any]:
    """Each file of records becomes an import job, a dataset and a pipeline in the project.

    Only existing routes are called, so every check and permission they apply still applies.
    The dataset and pipeline ids are made from the project, namespace and file name, so
    loading again replaces the datasets and re-runs the same pipelines: objects are updated,
    not duplicated, and links already made are skipped.
    """
    if not _LOAD_NAME.match(args.namespace):
        raise RuntimeError("--namespace must start with a letter and hold only letters, digits and '_'")
    files = sorted(path for path in args.records_dir.glob("*.json") if path.is_file())
    types = [path for path in files if not path.name.endswith(".links.json")]
    link_files = [path for path in files if path.name.endswith(".links.json")]
    if not types and not link_files:
        raise RuntimeError(f"No *.json record files in {args.records_dir}")
    for path in files:
        name = path.name[:-len(".links.json")] if path.name.endswith(".links.json") else path.name[:-len(".json")]
        if not _LOAD_NAME.match(name):
            raise RuntimeError(f"Unexpected record file name, nothing loaded: {path.name!r}")
    existing = {row.get("id") for row in _call(args.base_url, "/pipelines?" + parse.urlencode({"project_id": args.project}), args.token)
                if isinstance(row, dict)}
    # The installed types' declared properties: a record's other fields (`_object_id`, `_iri`,
    # a reference kept as a value) are left out of the object, so it holds only what its type
    # declares. A type the namespace does not hold stops the load before anything is written.
    declared = {row.get("id"): {name for name in (row.get("properties") or {}) if not str(name).startswith("__")}
                for row in _call(args.base_url, "/object-types?" + parse.urlencode({"project_id": args.project}), args.token)
                if isinstance(row, dict)}
    missing = [path.name for path in types if f"{args.namespace}__{path.name[:-len('.json')]}" not in declared]
    if missing:
        raise RuntimeError(f"Nothing loaded: no installed type in {args.project} under {args.namespace} for {', '.join(missing)}")
    loaded = []
    for path, is_link in [(path, False) for path in types] + [(path, True) for path in link_files]:
        name = path.name[:-len(".links.json")] if is_link else path.name[:-len(".json")]
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise RuntimeError(f"{path.name} must hold a JSON list of records")
        target = f"{args.namespace}__{name}"
        stem = f"{args.project}_{args.namespace}_{name}" + ("_links" if is_link else "")
        if is_link:
            step = {"operation": "link_objects", "link_type_id": target,
                    "source_object_id_field": "source_id", "target_object_id_field": "target_id"}
        else:
            id_field = "_object_id" if rows and "_object_id" in rows[0] else "id"
            present = {key for row in rows for key in row}
            step = {"operation": "map_to_ontology", "object_type_id": target, "object_id_field": id_field,
                    "property_map": {name: f"${name}" for name in sorted(declared[target] & present)}, "omit_nulls": True}
            if "_iri" in present:
                step["iri_field"] = "_iri"  # kept on each object, and a record from another IRI refused (D8)
        job = _call(args.base_url, "/imports/json", args.token,
                    {"project_id": args.project, "display_name": f"{target} from {path.name}", "records": rows})
        _call(args.base_url, f"/imports/jobs/{parse.quote(job['id'], safe='')}/promote-to-dataset", args.token,
              {"dataset_id": stem, "replace": True})
        # The pipeline is named after its step as well, so a load whose step changed (another
        # property set, or the IRI check of D8) runs a pipeline made for it, not an earlier one.
        pipeline_id = f"load_{stem}_{hashlib.sha256(json.dumps(step, sort_keys=True).encode()).hexdigest()[:8]}"
        if pipeline_id not in existing:
            _call(args.base_url, "/pipelines", args.token, {"id": pipeline_id, "project_id": args.project,
                                                            "display_name": f"Load {target}", "input_asset_id": stem, "steps": [step]})
        run = _call(args.base_url, f"/pipelines/{parse.quote(pipeline_id, safe='')}/run", args.token, {})
        metrics = run.get("metrics") or {}
        loaded.append({"file": path.name, "target": target, "kind": "links" if is_link else "objects", "records": len(rows),
                       "dataset_id": stem, "pipeline_id": pipeline_id, "status": run.get("status"), "error": run.get("error"),
                       "objects_created": metrics.get("materialized_objects", 0), "objects_updated": metrics.get("updated_objects", 0),
                       "links_created": metrics.get("materialized_links", 0), "links_skipped": metrics.get("skipped_links", 0)})
    failed = [item for item in loaded if item["status"] != "SUCCESS"]
    return {"project_id": args.project, "namespace": args.namespace, "loaded": loaded, "failed": len(failed)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Consume governed Ontology Platform registry contracts.")
    parser.add_argument("--base-url", default=os.getenv("ONTOLOGY_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--token", default=os.getenv("ONTOLOGY_TOKEN"))
    commands = parser.add_subparsers(dest="command", required=True)

    list_parser = commands.add_parser("list", help="List published registry entries")
    list_parser.add_argument("--project", default="default")
    list_parser.add_argument("--channel")

    publish = commands.add_parser("publish", help="Publish an approved ontology revision")
    publish.add_argument("--project", default="default")
    publish.add_argument("--revision", required=True)
    publish.add_argument("--version", required=True)
    publish.add_argument("--channel", default="production")
    publish.add_argument("--allow-breaking", action="store_true")

    schema = commands.add_parser("schema", help="Export JSON Schema for a registry entry")
    schema.add_argument("--entry", required=True)
    schema.add_argument("--output", required=True, type=Path)

    sdk = commands.add_parser("sdk", help="Generate a typed client from a registry entry")
    sdk.add_argument("--entry", required=True)
    sdk.add_argument("--language", required=True, choices=["typescript", "python"])
    sdk.add_argument("--output-dir", required=True, type=Path)

    export_rdf = commands.add_parser("export-rdf", help="Write a package version as OWL 2 + SHACL (Turtle, JSON-LD or RDF/XML)")
    export_rdf.add_argument("--package", required=True)
    export_rdf.add_argument("--version", required=True)
    export_rdf.add_argument("--format", choices=["turtle", "jsonld", "rdfxml"])
    export_rdf.add_argument("--output", required=True, type=Path)

    import_rdf = commands.add_parser("import-rdf", help="Create a package version from an OWL/RDFS/SHACL file or a JSON Schema")
    import_rdf.add_argument("--package", required=True)
    import_rdf.add_argument("--version", required=True)
    import_rdf.add_argument("--format", choices=["turtle", "jsonld", "rdfxml", "jsonschema"])
    import_rdf.add_argument("--individuals", action="store_true",
                            help="carry the file's typed individuals as reference data of their types")
    import_rdf.add_argument("--input", required=True, type=Path, nargs="+",
                            help="a file, or several files or folders read as one model (a modular ontology such as FIBO)")

    rdf_records = commands.add_parser("rdf-records", help="Write the individuals in an RDF file as import-job records, one JSON file per class")
    rdf_records.add_argument("--input", required=True, type=Path, nargs="+",
                             help="a data file, or several files or folders read as one (I64)")
    rdf_records.add_argument("--format", choices=["turtle", "jsonld", "rdfxml"])
    rdf_records.add_argument("--output-dir", required=True, type=Path)
    rdf_records.add_argument("--id-prefix", default="", help="Prefix for every object id, e.g. the install namespace")
    rdf_records.add_argument("--model", type=Path, nargs="+", default=[],
                             help="the model's files or folder, when the data file holds no model, so references become links")
    load_records = commands.add_parser(
        "load-records",
        help="Load what rdf-records or json-records wrote into the types a package installed: an import job, "
             "a dataset and a pipeline per file, types before links, each pipeline run once")
    load_records.add_argument("--records-dir", required=True, type=Path)
    load_records.add_argument("--project", required=True)
    load_records.add_argument("--namespace", required=True, help="The namespace the package was installed under")
    add_data = commands.add_parser(
        "add-data",
        help="Bring an RDF data file into a project in one step: its records and links, then the load (I60)")
    add_data.add_argument("--input", required=True, type=Path, nargs="+",
                          help="a data file, or several files or folders read as one (I64)")
    add_data.add_argument("--format", choices=["turtle", "jsonld", "rdfxml"])
    add_data.add_argument("--model", type=Path, nargs="+", default=[],
                          help="the model's files or folder, when the data file holds no model")
    add_data.add_argument("--project", required=True)
    add_data.add_argument("--namespace", required=True, help="The namespace the package was installed under")
    add_data.add_argument("--id-prefix", default="", help="Prefix for every object id (default: the namespace and a colon)")
    add_data.add_argument("--keep-records", type=Path, help="a folder to keep the record files in")
    add_model = commands.add_parser(
        "add-model",
        help="Steps 1 to 5 of docs/ADDING_A_PROJECT.md in one: create the package if it is new, import the file "
             "as a version, stop if it does not validate, publish it, preview the install and install it")
    add_model.add_argument("--input", required=True, type=Path, nargs="+",
                           help="a file, or several files or folders read as one model (a modular ontology such as FIBO)")
    add_model.add_argument("--format", choices=["turtle", "jsonld", "rdfxml", "jsonschema"])
    add_model.add_argument("--package", required=True)
    add_model.add_argument("--version", required=True)
    add_model.add_argument("--project", required=True, help="The project to install the model into")
    add_model.add_argument("--namespace", required=True)
    add_model.add_argument("--owning-project", help="The project that owns a new package (default: --project)")
    add_model.add_argument("--organization", default="default", help="The organization of a new package")
    add_model.add_argument("--individuals", action="store_true", help="carry the file's individuals as reference data")
    add_model.add_argument("--allow-breaking", action="store_true", help="publish a breaking change under the same major version")
    add_model.add_argument("--allow-invalid-objects", action="store_true",
                           help="install even if objects already stored would break the new rules")
    json_records = commands.add_parser("json-records", help="Write JSON data, read against a JSON Schema, as import-job records and link rows")
    json_records.add_argument("--schema", required=True, type=Path)
    json_records.add_argument("--input", required=True, type=Path)
    json_records.add_argument("--output-dir", required=True, type=Path)
    json_records.add_argument("--id-prefix", default="", help="Prefix for every object id, e.g. the install namespace")
    json_records.add_argument("--package", default="records",
                              help="the package the schema was imported as, which names a root object with no title (I76)")
    add_source = commands.add_parser(
        "add-source",
        help="Connect another project's CSV, JSON or JSON Lines file to a project in one step: the type is made "
             "from its columns, each row becomes an object, and sync-source or watch keep it current")
    where = add_source.add_mutually_exclusive_group(required=True)
    where.add_argument("--file", type=Path, help="a file on this machine")
    where.add_argument("--url", help="an https address that serves the file (a public one: no ?query, no user:password@)")
    where.add_argument("--github", metavar="OWNER/REPO/PATH",
                       help="a file in a GitHub repository, read through GitHub's API with GITHUB_TOKEN or GH_TOKEN "
                            "from the environment when set (a private repository needs one)")
    add_source.add_argument("--ref", help="with --github: the branch, tag or commit (default: the repository's default branch)")
    add_source.add_argument("--project", required=True)
    add_source.add_argument("--id", help="the source's id (default: the file's name, made safe)")
    add_source.add_argument("--type", dest="object_type_id",
                            help="the object type to load into (default: the source's id; made from the columns when new)")
    add_source.add_argument("--key", help="the columns that name a row, comma-separated (default: found in the file)")
    add_source.add_argument("--records-path", help="in a JSON file, the part that holds the records, as a.b.c")
    add_source.add_argument("--format", choices=["csv", "json", "jsonl"], help="default: from the file's extension")
    add_source.add_argument("--name", help="a display name")
    sync_source = commands.add_parser(
        "sync-source", help="Load a connected file again: changed rows update, new rows are added, rows that are gone retire")
    sync_source.add_argument("--id", required=True)
    sync_source.add_argument("--file", type=Path, help="default: the file or address the source was connected from")
    sync_source.add_argument("--force", action="store_true", help="write even if the content has not changed")
    watch = commands.add_parser(
        "watch",
        help="Keep every connected file of a project current: read each file the sources were connected from, "
             "and sync the ones that changed, every --interval seconds")
    watch.add_argument("--project", required=True)
    watch.add_argument("--interval", type=float, default=10.0, help="seconds between looks at files (default 10)")
    watch.add_argument("--remote-interval", type=float, default=60.0,
                       help="seconds between looks at addresses and GitHub files (default 60; each look asks only "
                            "whether the file changed)")
    watch.add_argument("--once", action="store_true", help="look once and stop")
    return parser


_SOURCE_ID = re.compile(r"[^A-Za-z0-9_]+")


def _source_format(path: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix in (".jsonl", ".ndjson"):
        return "jsonl"
    if suffix == ".json":
        return "json"
    raise RuntimeError(f"Cannot tell the format of {path.name}; give --format csv, json or jsonl")


def _source_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise RuntimeError(f"No file at {path}")
    except UnicodeDecodeError:
        raise RuntimeError(f"{path} is not UTF-8 text")


# A file another project publishes rather than one on this machine. The command line fetches it;
# the server is sent the content, as for a file, and keeps the address as the source's location
# (never a token). `github:OWNER/REPO[@REF]:PATH` is read through GitHub's contents API, so a private
# repository works with a token from the environment, and a look that finds no change is a 304.
_GITHUB_LOCATION = re.compile(r"^github:(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)(?:@(?P<ref>[^:]+))?:(?P<path>[^?#]+)$")
REMOTE_MAX_BYTES = 20 * 1024 * 1024
_REMOTE_AGENT = "ontology-platform-cli"


def _is_remote(location: str | None) -> bool:
    return bool(location) and (location.startswith(("https://", "http://")) or location.startswith("github:"))


def _check_url(url: str) -> str:
    parts = parse.urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise RuntimeError("An address must be https (http only for this machine)")
    if parts.username or parts.password:
        raise RuntimeError("An address may not carry a user or password; use --github for a private repository")
    if parts.query or parts.fragment:
        raise RuntimeError("An address may not carry a ?query or #fragment, which is where links keep their tokens; "
                           "use --github for a private GitHub repository")
    return url


def _github_location(spec: str, ref: str | None) -> str:
    pieces = spec.strip("/").split("/", 2)
    if len(pieces) < 3 or not all(pieces):
        raise RuntimeError("--github takes OWNER/REPO/PATH, such as octo/models/out/signal.json")
    location = f"github:{pieces[0]}/{pieces[1]}" + (f"@{ref}" if ref else "") + f":{pieces[2]}"
    if not _GITHUB_LOCATION.match(location):
        raise RuntimeError(f"Not a GitHub file: {spec}")
    return location


def _remote_name(location: str) -> str:
    """The file name an address ends in: it names the source and says the format."""
    match = _GITHUB_LOCATION.match(location)
    path = match.group("path") if match else parse.urlsplit(location).path
    return parse.unquote(path.rstrip("/").rsplit("/", 1)[-1]) or "source"


def _fetch_remote(location: str, validator: Dict[str, str] | None = None) -> tuple[str | None, Dict[str, str]]:
    """The file at an address, or None when it has not changed since `validator` (the ETag and
    Last-Modified the last fetch returned). Returns the new validator with it."""
    headers = {"User-Agent": _REMOTE_AGENT}
    match = _GITHUB_LOCATION.match(location)
    if match:
        api = os.environ.get("ONTOLOGY_GITHUB_API", "https://api.github.com").rstrip("/")
        path = parse.quote(match.group("path"))
        url = f"{api}/repos/{match.group('owner')}/{match.group('repo')}/contents/{path}"
        if match.group("ref"):
            url += "?" + parse.urlencode({"ref": match.group("ref")})
        headers["Accept"] = "application/vnd.github.raw+json"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
        secret = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
    else:
        url = _check_url(location)
    if validator and validator.get("etag"):
        headers["If-None-Match"] = validator["etag"]
    if validator and validator.get("last_modified"):
        headers["If-Modified-Since"] = validator["last_modified"]
    try:
        with request.urlopen(request.Request(url, headers=headers), timeout=30) as response:
            data = response.read(REMOTE_MAX_BYTES + 1)
            seen = {"etag": response.headers.get("ETag") or "", "last_modified": response.headers.get("Last-Modified") or ""}
    except error.HTTPError as exc:
        if exc.code == 304:
            return None, dict(validator or {})
        hint = ""
        if match and exc.code in (401, 403, 404):
            hint = " (a private repository needs GITHUB_TOKEN or GH_TOKEN with read access to it)"
        raise RuntimeError(f"{_remote_name(location)}: the address answered {exc.code}{hint}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"{_remote_name(location)}: cannot reach the address: {exc.reason}") from exc
    if len(data) > REMOTE_MAX_BYTES:
        raise RuntimeError(f"{_remote_name(location)} is larger than {REMOTE_MAX_BYTES // (1024 * 1024)} MB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise RuntimeError(f"{_remote_name(location)} is not UTF-8 text")
    return text, seen


def _add_source(args: argparse.Namespace) -> Dict[str, Any]:
    if args.file is not None:
        path = args.file
        name, content, location = path.name, _source_text(path), str(path.resolve())
    else:
        location = _github_location(args.github, args.ref) if args.github else _check_url(args.url)
        name = _remote_name(location)
        content, _ = _fetch_remote(location)
        path = Path(name)
    source_id = args.id or _SOURCE_ID.sub("_", Path(name).stem).strip("_") or "source"
    if not source_id[0].isalpha():
        source_id = "src_" + source_id
    body: Dict[str, Any] = {"id": source_id, "project_id": args.project, "format": _source_format(path, args.format),
                            "content": content, "location": location}
    if args.object_type_id:
        body["object_type_id"] = args.object_type_id
    if args.key:
        body["key_fields"] = [name.strip() for name in args.key.split(",") if name.strip()]
    if args.records_path:
        body["records_path"] = args.records_path
    if args.name:
        body["display_name"] = args.name
    return _call(args.base_url, "/file-sources", args.token, body)


def _sync_source(base_url: str, token: str | None, source: Dict[str, Any], path: Path | None, force: bool,
                 content: str | None = None) -> Dict[str, Any]:
    location = source.get("location")
    if path is None and content is None and _is_remote(location):
        content, _ = _fetch_remote(location)
    if content is not None and path is None:
        body = {"content": content, "force": force, "location": location}
    else:
        target = path or (Path(location) if location else None)
        if target is None:
            raise RuntimeError(f"Source {source['id']} was connected without a path; give --file")
        body = {"content": _source_text(target), "force": force, "location": str(target.resolve())}
    return _call(base_url, f"/file-sources/{parse.quote(source['id'], safe='')}/sync", token, body)


def _watch(args: argparse.Namespace) -> Dict[str, Any]:
    """Look at each source's file every interval; sync the ones whose size or time changed (and
    all of them on the first look). A source connected from an address or a GitHub file is asked
    every --remote-interval whether it changed (If-None-Match / If-Modified-Since), and synced
    when it did. The server compares the content, so a file touched but not changed answers
    UNCHANGED and writes nothing. One JSON line per sync that did something or failed; a missing
    file, an address that cannot be read, or a platform that does not answer is reported once
    until it comes back. While the platform does not answer nothing is counted as loaded, so
    what changed meanwhile is loaded when it answers again."""
    seen: Dict[str, tuple] = {}
    validators: Dict[str, Dict[str, str]] = {}
    remote_due: Dict[str, float] = {}
    missing: set = set()
    totals = {"looks": 0, "synced": 0, "unchanged": 0, "failed": 0}
    server_down = False
    while True:
        totals["looks"] += 1
        try:
            sources = _call(args.base_url, "/file-sources?" + parse.urlencode({"project_id": args.project}), args.token)["sources"]
        except ServerUnreachable as exc:
            if args.once:
                raise
            if not server_down:
                server_down = True
                print(json.dumps({"status": "SERVER_UNREACHABLE", "error": str(exc)[:500]}), flush=True)
            time.sleep(max(1.0, float(args.interval)))
            continue
        if server_down:
            server_down = False
            print(json.dumps({"status": "SERVER_BACK"}), flush=True)
        for source in sources:
            location = source.get("location")
            if not location or source.get("parent_id"):
                continue  # a child source is synced with its parent, from the same file
            if _is_remote(location):
                due = remote_due.get(source["id"], 0.0)
                if time.monotonic() < due:
                    continue
                remote_due[source["id"]] = time.monotonic() + max(5.0, float(args.remote_interval))
                try:
                    content, validator = _fetch_remote(location, validators.get(source["id"]))
                except RuntimeError as exc:
                    if source["id"] not in missing:
                        missing.add(source["id"])
                        totals["failed"] += 1
                        print(json.dumps({"source": source["id"], "status": "UNREACHABLE", "error": str(exc)[:500]}), flush=True)
                    continue
                missing.discard(source["id"])
                if content is None:
                    continue  # not modified since the last look
                try:
                    result = _sync_source(args.base_url, args.token, source, None, False, content=content)["sync"]
                except ServerUnreachable:
                    remote_due.pop(source["id"], None)  # not loaded: fetched again once the platform answers
                    continue
                except RuntimeError as exc:
                    validators[source["id"]] = validator  # the platform's answer stands until the file changes
                    totals["failed"] += 1
                    print(json.dumps({"source": source["id"], "status": "FAILED", "error": str(exc)[:2000]}), flush=True)
                    continue
                validators[source["id"]] = validator
                _report_sync(source, result, totals)
                continue
            path = Path(location)
            try:
                stat = path.stat()
            except OSError:
                if source["id"] not in missing:
                    missing.add(source["id"])
                    print(json.dumps({"source": source["id"], "status": "MISSING_FILE", "path": location}), flush=True)
                continue
            missing.discard(source["id"])
            mark = (stat.st_size, stat.st_mtime_ns)
            if seen.get(source["id"]) == mark:
                continue
            try:
                result = _sync_source(args.base_url, args.token, source, path, False)["sync"]
            except ServerUnreachable:
                continue  # not loaded: looked at again once the platform answers
            except RuntimeError as exc:
                totals["failed"] += 1
                print(json.dumps({"source": source["id"], "status": "FAILED", "error": str(exc)[:2000]}), flush=True)
                seen[source["id"]] = mark  # tried this version; a new edit is looked at again
                continue
            seen[source["id"]] = mark
            _report_sync(source, result, totals)
        if args.once:
            return {"project_id": args.project, **totals}
        time.sleep(max(1.0, float(args.interval)))


def _report_sync(source: Dict[str, Any], result: Dict[str, Any], totals: Dict[str, int]) -> None:
    """One JSON line for each of a sync's sources that changed or failed; counts the rest."""
    for one in [{"id": source["id"], **result}] + list(result.get("children") or []):
        if one.get("status") == "UNCHANGED":
            totals["unchanged"] += 1
            continue
        if one.get("status") == "FAILED":
            totals["failed"] += 1
            print(json.dumps({"source": one["id"], "status": "FAILED", "error": one.get("error"),
                              "rows": one.get("rows")}, default=str)[:4000], flush=True)
            continue
        totals["synced"] += 1
        links = one.get("links") or {}
        moved = {f"links_{name}": links[name] for name in ("added", "removed") if links.get(name)}
        print(json.dumps({"source": one["id"], "status": one.get("status"),
                          **{name: one.get(name, 0) for name in ("rows", "created", "updated", "retired", "reactivated")},
                          **moved}),
              flush=True)


def _rdf_format(path: Path, explicit: str | None, reading: bool = False) -> str:
    if explicit:
        return explicit
    name = path.name.lower()
    if name.endswith(".schema.json") or (reading and path.suffix.lower() in (".yaml", ".yml")):
        # A YAML file is a JSON Schema or an OpenAPI document written in YAML, as most are (I74).
        return "jsonschema"
    if path.suffix.lower() in (".rdf", ".owl", ".xml"):
        # RDF/XML, read since I25 and written since I42.
        return "rdfxml"
    return "jsonld" if path.suffix.lower() in (".jsonld", ".json") else "turtle"


MODEL_SUFFIXES = (".ttl", ".rdf", ".owl", ".xml", ".jsonld")


def _is_rdfxml(path: Path) -> bool:
    """Whether an .xml file in a folder is RDF: Protégé keeps an XML catalog (catalog-v001.xml)
    beside the ontology, which is not a model."""
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        head = handle.read(4096)
    return "http://www.w3.org/1999/02/22-rdf-syntax-ns#" in head


def _model_files(inputs: List[Path]) -> List[Path]:
    """The files named, with a folder standing for every model file under it (I50)."""
    found: List[Path] = []
    for item in inputs:
        if item.is_dir():
            found.extend(sorted(path for path in item.rglob("*") if path.is_file() and path.suffix.lower() in MODEL_SUFFIXES
                                and (path.suffix.lower() != ".xml" or _is_rdfxml(path))))
        else:
            found.append(item)
    if not found:
        raise RuntimeError("No model file was found in " + ", ".join(str(item) for item in inputs))
    return found


YAML_NODE_LIMIT = 2_000_000


def _yaml_loader() -> Any:
    """YAML's safe loader, reading scalars as YAML 1.2 does, as OpenAPI 3.1 says: only
    true/false are booleans (YAML 1.1 also takes yes, no, on and off, so Ontario's `ON` in an
    enum became true), and a date stays text, since JSON has none (I74)."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    Loader.yaml_implicit_resolvers = {
        first: [(tag, pattern) for tag, pattern in resolvers if tag not in ("tag:yaml.org,2002:bool", "tag:yaml.org,2002:timestamp")]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()}
    Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))
    return Loader


def _json_size(value: Any, sizes: Dict[int, int], path: set) -> int:
    """How many values `value` holds once its YAML aliases are written out, each shared value
    counted once per place it appears, without writing them; a value that holds itself is
    refused (I74)."""
    if not isinstance(value, (dict, list)):
        return 1
    key = id(value)
    if key in path:
        raise RuntimeError("The YAML file refers to itself through an alias")
    if key in sizes:
        return sizes[key]
    path.add(key)
    children = value.values() if isinstance(value, dict) else value
    total = 1
    for child in children:
        total += _json_size(child, sizes, path)
        if total > YAML_NODE_LIMIT:
            break
    path.discard(key)
    sizes[key] = total
    return total


def _read_text(path: Path) -> str:
    """A file's text; a YAML file as the JSON it holds (I74), read with YAML's safe loader,
    which builds plain data only, since the file may come from anyone. Aliases that would
    write out to more than two million values are refused before they are written."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() not in (".yaml", ".yml"):
        return text
    try:
        import yaml
    except ImportError as exc:  # PyYAML is in oms/requirements.txt
        raise RuntimeError("Reading a YAML file needs PyYAML (pip install -r oms/requirements.txt)") from exc
    try:
        data = yaml.load(text, Loader=_yaml_loader())  # noqa: S506 - a SafeLoader subclass
    except (yaml.YAMLError, ValueError, TypeError) as exc:
        raise RuntimeError(f"{path.name} is not valid YAML: {str(exc)[:300]}") from exc
    if _json_size(data, {}, set()) > YAML_NODE_LIMIT:
        raise RuntimeError(f"{path.name} holds more than {YAML_NODE_LIMIT} values once its aliases are written out")
    try:
        return json.dumps(data)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"{path.name} holds values JSON cannot: {str(exc)[:300]}") from exc


def _import_body(args: argparse.Namespace) -> Dict[str, Any]:
    paths = _model_files(list(args.input))
    body: Dict[str, Any] = {"version": args.version, "individuals_as_reference_data": bool(getattr(args, "individuals", False))}
    if len(paths) == 1:
        body.update(format=_rdf_format(paths[0], args.format, reading=True), content=_read_text(paths[0]))
    else:
        body["files"] = [{"format": _rdf_format(path, args.format, reading=True), "content": _read_text(path)} for path in paths]
    return body


def _add_data(args: argparse.Namespace) -> Dict[str, Any]:
    """rdf-records, then load-records, through the same routes (I60). The records are written to
    a temporary folder unless `--keep-records` names one."""
    prefix = args.id_prefix if args.id_prefix else f"{args.namespace}:"
    if len(prefix) > 64:
        raise RuntimeError("The namespace is too long to be the id prefix; give --id-prefix (64 characters at most)")
    if args.keep_records and args.keep_records.exists() and (any(args.keep_records.glob("*.json"))
                                                             or any(args.keep_records.glob("set_aside/*.json"))):
        raise RuntimeError(f"{args.keep_records} already holds record files, which would be loaded too; give an empty folder")
    with tempfile.TemporaryDirectory() as scratch:
        folder = args.keep_records or Path(scratch)
        records = execute(argparse.Namespace(command="rdf-records", base_url=args.base_url, token=args.token, input=args.input,
                                             format=args.format, output_dir=folder, id_prefix=prefix, model=args.model))
        # Individuals of a class the package did not install (one of another ontology's, say)
        # have nowhere to land; their files, and links of link types not installed, are set
        # aside and reported, so the rest loads (I64). load-records alone still refuses them.
        query = parse.urlencode({"project_id": args.project})
        object_types = {row.get("id"): row for row in _call(args.base_url, "/object-types?" + query, args.token) if isinstance(row, dict)}
        link_types = {row.get("id") for row in _call(args.base_url, "/link-types?" + query, args.token) if isinstance(row, dict)}
        # What is set aside is moved, not deleted, into set_aside/ beside the records, so it can
        # be loaded once its type is installed or its data fixed (kept with --keep-records).
        aside = folder / "set_aside"
        skipped, incomplete = [], []
        for path in sorted(folder.glob("*.json")):
            is_links = path.name.endswith(".links.json")
            name = path.name[:-len(".links.json")] if is_links else path.name[:-len(".json")]
            target = f"{args.namespace}__{name}"
            if target not in (link_types if is_links else object_types):
                rows = json.loads(path.read_text(encoding="utf-8"))
                aside.mkdir(exist_ok=True)
                path.replace(aside / path.name)
                skipped.append({"file": path.name, "records": len(rows) if isinstance(rows, list) else 0})
                continue
            if is_links:
                continue
            # A record without a value the type requires would fail its whole file; such
            # records are set aside and named, and the rest of the file loads (I64).
            required = sorted(prop for prop, spec in (object_types[target].get("properties") or {}).items()
                              if isinstance(spec, dict) and spec.get("required") and str(spec.get("status", "active")).lower() == "active")
            if not required:
                continue
            rows = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                continue
            kept, lacking = [], []
            for row in rows:
                complete = not isinstance(row, dict) or all(row.get(prop) not in (None, "") for prop in required)
                (kept if complete else lacking).append(row)
            if lacking:
                aside.mkdir(exist_ok=True)
                _atomic_write(aside / path.name, json.dumps(lacking, indent=2, sort_keys=True) + "\n")
                incomplete.append({"file": path.name, "records": len(lacking), "required": required,
                                   "ids": [str(row.get("id")) for row in lacking[:10]]})
                if kept:
                    _atomic_write(path, json.dumps(kept, indent=2, sort_keys=True) + "\n")
                else:
                    path.unlink()
        if not any(folder.glob("*.json")):
            return {"counts": records["counts"], "link_counts": records["link_counts"], "notes": records["notes"],
                    "skipped": skipped, "incomplete": incomplete,
                    "set_aside": str(aside.resolve()) if args.keep_records and aside.exists() else None, "loaded": [], "failed": 0}
        loaded = _load_records(argparse.Namespace(base_url=args.base_url, token=args.token, records_dir=folder,
                                                  project=args.project, namespace=args.namespace))
    return {"counts": records["counts"], "link_counts": records["link_counts"], "notes": records["notes"], "skipped": skipped,
            "incomplete": incomplete, "set_aside": str(aside.resolve()) if args.keep_records and aside.exists() else None, **loaded}


def _add_model(args: argparse.Namespace) -> Dict[str, Any]:
    """Import, validate, publish and install one model file, stopping at the first refusal (I31)."""
    package = parse.quote(args.package, safe="")
    version = parse.quote(args.version, safe="")
    steps: List[Dict[str, Any]] = []
    try:
        _call(args.base_url, f"/ontology-packages/{package}", args.token)
        steps.append({"step": "package", "created": False})
    except RuntimeError as exc:
        if "returned 404" not in str(exc):
            raise
        _call(args.base_url, "/ontology-packages", args.token,
              {"id": args.package, "organization_id": args.organization,
               "owning_project_id": args.owning_project or args.project, "display_name": args.package})
        steps.append({"step": "package", "created": True})
    body = _import_body(args)
    fmt = body.get("format") or sorted({item["format"] for item in body["files"]})
    imported = _call(args.base_url, f"/ontology-packages/{package}/versions/import-rdf", args.token, body)
    notes = (imported.get("import_report") or {}).get("notes") or []
    steps.append({"step": "import", "format": fmt, "files": len(body.get("files") or [1]), "checksum": imported["checksum"],
                  "notes": sorted({note.get("code") for note in notes if note.get("code")})})
    validation = _call(args.base_url, f"/ontology-packages/{package}/versions/{version}/validate", args.token, {})
    if validation.get("status") != "PASS":
        steps.append({"step": "validate", "status": validation.get("status"),
                      "errors": [issue for issue in validation.get("issues") or [] if issue.get("severity") == "ERROR"][:20]})
        return {"package_id": args.package, "version": args.version, "steps": steps, "failed": "validate"}
    steps.append({"step": "validate", "status": "PASS"})
    published = _call(args.base_url, f"/ontology-packages/{package}/versions/{version}/publish", args.token,
                      {"expected_checksum": imported["checksum"], "allow_breaking": bool(args.allow_breaking)})
    steps.append({"step": "publish", "status": published.get("status"),
                  "compared_with": (published.get("validation") or {}).get("compared_with")})
    install_body = {"target_project_id": args.project, "namespace": args.namespace, "expected_checksum": imported["checksum"],
                    "allow_invalid_objects": bool(args.allow_invalid_objects)}
    preview = _call(args.base_url, f"/ontology-packages/{package}/versions/{version}/install/preview", args.token, install_body)
    impact = preview.get("impact") or {}
    if preview.get("would_be_refused"):
        steps.append({"step": "install", "refused": True, "newly_invalid_objects": impact.get("newly_invalid_objects"),
                      "newly_invalid_links": impact.get("newly_invalid_links")})
        return {"package_id": args.package, "version": args.version, "steps": steps, "failed": "install"}
    installed = _call(args.base_url, f"/ontology-packages/{package}/versions/{version}/install", args.token, install_body)
    steps.append({"step": "install", "installation_id": installed.get("id"), "namespace": args.namespace,
                  "resources": len(installed.get("installed_resources") or []),
                  "reference_data": (installed.get("impact") or {}).get("reference_data")})
    return {"package_id": args.package, "version": args.version, "project": args.project, "steps": steps}


def execute(args: argparse.Namespace) -> Dict[str, Any]:
    if args.command == "list":
        query = {"project_id": args.project}
        if args.channel:
            query["channel"] = args.channel
        return _call(args.base_url, "/ontology/registry?" + parse.urlencode(query), args.token)
    if args.command == "publish":
        return _call(args.base_url, "/ontology/registry/publish", args.token, {
            "project_id": args.project, "revision_id": args.revision, "version": args.version,
            "channel": args.channel, "allow_breaking": args.allow_breaking,
        })
    if args.command == "schema":
        result = _call(args.base_url, f"/ontology/registry/{parse.quote(args.entry, safe='')}/schema", args.token)
        _atomic_write(args.output, json.dumps(result["schema"], indent=2, sort_keys=True) + "\n")
        return {"registry_id": result["registry_id"], "checksum": result["checksum"], "output": str(args.output.resolve())}
    if args.command == "sdk":
        result = _call(args.base_url, f"/ontology/registry/{parse.quote(args.entry, safe='')}/sdk/{args.language}", args.token)
        written = _write_sdk_files(args.output_dir, result["files"])
        return {"registry_id": result["registry_id"], "checksum": result["checksum"], "language": args.language, "files": written}
    if args.command == "export-rdf":
        fmt = _rdf_format(args.output, args.format)
        path = (f"/ontology-packages/{parse.quote(args.package, safe='')}/versions/{parse.quote(args.version, safe='')}"
                f"/export/rdf?format={fmt}")
        result = _call(args.base_url, path, args.token)
        _atomic_write(args.output, result["content"])
        return {"package_id": result["package_id"], "version": result["version"], "checksum": result["checksum"],
                "format": fmt, "output": str(args.output.resolve())}
    if args.command == "import-rdf":
        result = _call(args.base_url, f"/ontology-packages/{parse.quote(args.package, safe='')}/versions/import-rdf",
                       args.token, _import_body(args))
        return {"package_id": result["package_id"], "version": result["version"], "checksum": result["checksum"],
                "validation": result["validation"]["status"], "import_report": result["import_report"]}
    if args.command == "add-model":
        return _add_model(args)
    if args.command == "rdf-records":
        inputs = args.input if isinstance(args.input, list) else [args.input]
        paths = _model_files(list(inputs))
        body: Dict[str, Any] = {"id_prefix": args.id_prefix}
        if len(paths) == 1:
            body.update(format=_rdf_format(paths[0], args.format, reading=True), content=paths[0].read_text(encoding="utf-8"))
        else:
            body["files"] = [{"format": _rdf_format(path, args.format, reading=True), "content": path.read_text(encoding="utf-8")}
                             for path in paths]
        if args.model:
            body["model"] = [{"format": _rdf_format(path, None, reading=True), "content": path.read_text(encoding="utf-8")}
                             for path in _model_files(list(args.model))]
        result = _call(args.base_url, "/ontology-packages/rdf/records", args.token, body)
        written = []
        for class_name, rows in sorted(result["records"].items()):
            target = args.output_dir / _safe_file_name(f"{class_name}.json")
            _atomic_write(target, json.dumps(rows, indent=2, sort_keys=True) + "\n")
            written.append(str(target.resolve()))
        for link_id, rows in sorted(result.get("links", {}).items()):
            target = args.output_dir / _safe_file_name(f"{link_id}.links.json")
            _atomic_write(target, json.dumps(rows, indent=2, sort_keys=True) + "\n")
            written.append(str(target.resolve()))
        return {"counts": result["counts"], "link_counts": result.get("link_counts", {}), "files": written, "notes": result["notes"]}
    if args.command == "load-records":
        return _load_records(args)
    if args.command == "add-data":
        return _add_data(args)
    if args.command == "add-source":
        return _add_source(args)
    if args.command == "sync-source":
        source = _call(args.base_url, f"/file-sources/{parse.quote(args.id, safe='')}", args.token)
        return _sync_source(args.base_url, args.token, source, args.file, args.force)
    if args.command == "watch":
        return _watch(args)
    if args.command == "json-records":
        try:
            schema_doc, instances = json.loads(_read_text(args.schema)), json.loads(_read_text(args.input))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"json-records reads JSON, and a file given is not JSON ({exc.msg}, line {exc.lineno}). "
                               "For a CSV or JSON Lines file, or JSON with no schema, use add-source.")
        result = _call(args.base_url, "/ontology-packages/json/records", args.token,
                       {"schema": schema_doc,
                        "instances": instances, "id_prefix": args.id_prefix,
                        "package_id": getattr(args, "package", "records") or "records"})
        written = []
        for name, rows in sorted(result["records"].items()):
            target = args.output_dir / _safe_file_name(f"{name}.json")
            _atomic_write(target, json.dumps(rows, indent=2, sort_keys=True) + "\n")
            written.append(str(target.resolve()))
        for link_id, rows in sorted(result["links"].items()):
            target = args.output_dir / _safe_file_name(f"{link_id}.links.json")
            _atomic_write(target, json.dumps(rows, indent=2, sort_keys=True) + "\n")
            written.append(str(target.resolve()))
        return {"counts": result["counts"], "link_counts": result["link_counts"], "files": written, "notes": result["notes"]}
    raise RuntimeError(f"Unsupported command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = execute(args)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 1 if isinstance(result, dict) and result.get("failed") else 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

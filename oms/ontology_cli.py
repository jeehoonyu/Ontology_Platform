"""Dependency-free CLI for published ontology registry contracts.

Examples:
  python oms/ontology_cli.py list --project default
  python oms/ontology_cli.py schema --entry ontology_registry_... --output ontology.schema.json
  python oms/ontology_cli.py sdk --entry ontology_registry_... --language typescript --output-dir generated
  python oms/ontology_cli.py export-rdf --package trading --version 1.0.0 --output trading.ttl
  python oms/ontology_cli.py import-rdf --package trading --version 1.1.0 --input model.ttl
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict
from urllib import error, parse, request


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
        raise RuntimeError(f"Cannot connect to Ontology Platform at {base_url}: {exc.reason}") from exc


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

    export_rdf = commands.add_parser("export-rdf", help="Write a package version as OWL 2 + SHACL (Turtle or JSON-LD)")
    export_rdf.add_argument("--package", required=True)
    export_rdf.add_argument("--version", required=True)
    export_rdf.add_argument("--format", choices=["turtle", "jsonld"])
    export_rdf.add_argument("--output", required=True, type=Path)

    import_rdf = commands.add_parser("import-rdf", help="Create a package version from an OWL/RDFS/SHACL file or a JSON Schema")
    import_rdf.add_argument("--package", required=True)
    import_rdf.add_argument("--version", required=True)
    import_rdf.add_argument("--format", choices=["turtle", "jsonld", "jsonschema"])
    import_rdf.add_argument("--input", required=True, type=Path)

    rdf_records = commands.add_parser("rdf-records", help="Write the individuals in an RDF file as import-job records, one JSON file per class")
    rdf_records.add_argument("--input", required=True, type=Path)
    rdf_records.add_argument("--format", choices=["turtle", "jsonld"])
    rdf_records.add_argument("--output-dir", required=True, type=Path)
    rdf_records.add_argument("--id-prefix", default="", help="Prefix for every object id, e.g. the install namespace")
    json_records = commands.add_parser("json-records", help="Write JSON data, read against a JSON Schema, as import-job records and link rows")
    json_records.add_argument("--schema", required=True, type=Path)
    json_records.add_argument("--input", required=True, type=Path)
    json_records.add_argument("--output-dir", required=True, type=Path)
    json_records.add_argument("--id-prefix", default="", help="Prefix for every object id, e.g. the install namespace")
    return parser


def _rdf_format(path: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    name = path.name.lower()
    if name.endswith(".schema.json"):
        return "jsonschema"
    return "jsonld" if path.suffix.lower() in (".jsonld", ".json") else "turtle"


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
        fmt = _rdf_format(args.input, args.format)
        content = args.input.read_text(encoding="utf-8")
        result = _call(args.base_url, f"/ontology-packages/{parse.quote(args.package, safe='')}/versions/import-rdf",
                       args.token, {"version": args.version, "format": fmt, "content": content})
        return {"package_id": result["package_id"], "version": result["version"], "checksum": result["checksum"],
                "validation": result["validation"]["status"], "import_report": result["import_report"]}
    if args.command == "rdf-records":
        fmt = _rdf_format(args.input, args.format)
        result = _call(args.base_url, "/ontology-packages/rdf/records", args.token,
                       {"format": fmt, "content": args.input.read_text(encoding="utf-8"), "id_prefix": args.id_prefix})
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
    if args.command == "json-records":
        result = _call(args.base_url, "/ontology-packages/json/records", args.token,
                       {"schema": json.loads(args.schema.read_text(encoding="utf-8")),
                        "instances": json.loads(args.input.read_text(encoding="utf-8")), "id_prefix": args.id_prefix})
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
        print(json.dumps(execute(args), indent=2, sort_keys=True))
        return 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

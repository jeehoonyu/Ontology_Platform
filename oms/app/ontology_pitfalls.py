"""Known ontology modelling mistakes, found by name, from the OOPS! pitfall catalogue.

I5 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22.

The OOPS! catalogue (oops.linkeddata.es/catalogue.jsp, Poveda-Villalon et al.) lists 41
recurring mistakes in ontologies, P01 to P41, each graded critical, important or minor.
Most are about OWL constructs this platform does not have -- `owl:allValuesFrom`, property
chains, symmetric and transitive properties, namespaces. The ten below apply to an
ontology of object types, properties and link types, and each is reported under its
catalogue code and name so that a reader can look it up there.

Nothing here blocks anything. A pitfall is advice: package validation carries the list
beside its verdict without changing the verdict, and `GET /ontology/pitfalls` reports a
project's ontology as it stands.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from . import models

CATALOGUE = "http://oops.linkeddata.es/catalogue.jsp"

PITFALLS: Dict[str, Dict[str, str]] = {
    "P03": {"name": 'Creating the relationship "is" instead of using rdfs:subClassOf, rdf:type or owl:sameAs', "importance": "critical"},
    "P04": {"name": "Creating unconnected ontology elements", "importance": "minor"},
    "P07": {"name": "Merging different concepts in the same class", "importance": "minor"},
    "P08": {"name": "Missing annotations", "importance": "minor"},
    "P21": {"name": "Using a miscellaneous class", "importance": "minor"},
    "P22": {"name": "Using different naming conventions in the ontology", "importance": "minor"},
    "P23": {"name": "Duplicating a datatype already provided by the implementation language", "importance": "important"},
    "P32": {"name": "Several classes with the same label", "importance": "minor"},
    "P35": {"name": "Untyped property", "importance": "important"},
    "P41": {"name": "No license declared", "importance": "important"},
}

_IS_RELATIONS = {"is", "isa", "isan", "istypeof", "typeof", "kindof", "isakindof", "subclassof", "issubclassof", "instanceof", "isinstanceof"}
_MISC_WORDS = {"misc", "miscellaneous", "other", "others", "various", "etc", "general", "generic", "stuff", "things"}
_DATATYPE_NAMES = {"string", "text", "integer", "int", "long", "short", "byte", "float", "double", "decimal", "number",
                   "boolean", "bool", "date", "datetime", "timestamp", "time"}


def words(name: str) -> List[str]:
    """The words of an identifier or label, across camelCase, snake_case, kebab-case and spaces."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [word.lower() for word in re.split(r"[^A-Za-z0-9]+", spaced) if word]


def convention(name: str) -> Optional[str]:
    """camel, snake, pascal or kebab; None for a single lower-case word, which fits every convention."""
    if re.fullmatch(r"[a-z][a-z0-9]*", name):
        return None
    if re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", name):
        return "snake"
    if re.fullmatch(r"[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+", name):
        return "camel"
    if re.fullmatch(r"[A-Z][a-z0-9]*(?:[A-Z][a-z0-9]*)*", name):
        return "pascal"
    if re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+", name):
        return "kebab"
    return "other"


def _finding(found: List[Dict[str, Any]], code: str, subject_type: str, subject: str, message: str, **extra: Any) -> None:
    found.append({"code": code, "name": PITFALLS[code]["name"], "importance": PITFALLS[code]["importance"],
                  "subject_type": subject_type, "subject": subject, "message": message, **extra})


def scan(manifest: Dict[str, Any], *, package: bool = True) -> Dict[str, Any]:
    """The pitfalls in a manifest-shaped ontology: object_types, link_types, and for a package its license."""
    found: List[Dict[str, Any]] = []
    object_types = [item for item in manifest.get("object_types") or [] if isinstance(item, dict)]
    link_types = [item for item in manifest.get("link_types") or [] if isinstance(item, dict)]

    for link in link_types:
        for text in (str(link.get("id", "")), str(link.get("display_name") or "")):
            if text and "".join(words(text)) in _IS_RELATIONS:
                _finding(found, "P03", "link_type", str(link.get("id")),
                         f"Link type '{text}' says one thing is another. A kind of thing is a type of its own, or an interface it implements, not a link.")
                break

    connected = {str(link.get(end)) for link in link_types for end in ("source_object_type_id", "target_object_type_id")}
    if len(object_types) > 1:
        for item in object_types:
            if str(item.get("id")) not in connected:
                _finding(found, "P04", "object_type", str(item.get("id")),
                         "No link type starts or ends here, so nothing can be reached from this type or reach it.")

    for item in object_types:
        type_id = str(item.get("id"))
        type_words = words(type_id) + words(str(item.get("display_name") or ""))
        if "and" in type_words[1:-1] or "or" in type_words[1:-1]:
            _finding(found, "P07", "object_type", type_id,
                     "The name joins two concepts with 'and' or 'or'. Each is usually a type of its own, with a link between them.")
        if set(type_words) & _MISC_WORDS:
            _finding(found, "P21", "object_type", type_id,
                     "A catch-all type collects things that share no definition. Give each kind its own type.")
        name_words = words(type_id)
        if "".join(name_words) in _DATATYPE_NAMES or "".join(words(str(item.get("display_name") or ""))) in _DATATYPE_NAMES:
            _finding(found, "P23", "object_type", type_id,
                     "The type is named after a datatype the platform already provides. Use a property of that base type instead.")
        if not str(item.get("description") or "").strip():
            _finding(found, "P08", "object_type", type_id, "The object type has no description.")
        properties = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        bare = sorted(name for name, spec in properties.items()
                      if not name.startswith("__") and isinstance(spec, dict) and not spec.get("description") and not spec.get("display_name"))
        if bare and len(bare) == len([name for name in properties if not name.startswith("__")]):
            _finding(found, "P08", "object_type", type_id,
                     f"None of its {len(bare)} properties has a description or display name.", properties=bare[:20])
        for name, spec in sorted(properties.items()):
            if name.startswith("__"):
                continue
            if not isinstance(spec, dict) or not (spec.get("base_type") or spec.get("type")):
                _finding(found, "P35", "property", f"{type_id}.{name}",
                         "The property declares no type, so any value is accepted and nothing downstream knows what it holds.")
    for link in link_types:
        if not str(link.get("description") or "").strip() and not str(link.get("display_name") or "").strip():
            _finding(found, "P08", "link_type", str(link.get("id")), "The link type has neither a display name nor a description.")

    property_styles: Dict[str, List[str]] = defaultdict(list)
    for item in object_types:
        properties = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        for name in properties:
            if name.startswith("__"):
                continue
            style = convention(name)
            if style:
                property_styles[style].append(f"{item.get('id')}.{name}")
    if len(property_styles) > 1:
        counts = {style: len(names) for style, names in property_styles.items()}
        majority = max(counts, key=lambda style: (counts[style], style))
        minority = sorted(name for style, names in property_styles.items() if style != majority for name in names)
        _finding(found, "P22", "ontology", "properties",
                 f"Property names mix conventions ({', '.join(f'{count} {style}' for style, count in sorted(counts.items()))}). Most are {majority}.",
                 conventions=counts, outliers=minority[:20])
    type_styles = Counter(style for style in (convention(str(item.get("id", ""))) for item in object_types) if style)
    if len(type_styles) > 1:
        _finding(found, "P22", "ontology", "object_types",
                 f"Object type ids mix conventions ({', '.join(f'{count} {style}' for style, count in sorted(type_styles.items()))}).",
                 conventions=dict(type_styles))

    labels: Dict[str, List[str]] = defaultdict(list)
    for item in object_types:
        label = " ".join(words(str(item.get("display_name") or item.get("id") or "")))
        if label:
            labels[label].append(str(item.get("id")))
    for label, ids in sorted(labels.items()):
        if len(ids) > 1:
            _finding(found, "P32", "object_type", ", ".join(sorted(ids)),
                     f"{len(ids)} object types are labelled '{label}', so a reader cannot tell them apart by name.", object_types=sorted(ids))

    if package and not str(manifest.get("license") or "").strip():
        _finding(found, "P41", "package", str(manifest.get("package_id") or ""),
                 "The package declares no license, so another project cannot tell whether it may reuse it. Add a 'license' to the manifest.")

    importance = Counter(item["importance"] for item in found)
    return {
        "catalogue": CATALOGUE,
        "checked": sorted(code for code in PITFALLS if package or code != "P41"),
        "summary": {"critical": importance["critical"], "important": importance["important"], "minor": importance["minor"], "total": len(found)},
        "pitfalls": found,
    }


def project_manifest(db: Session, project_id: str) -> Dict[str, Any]:
    """A project's ontology in manifest shape: two queries, plus one for each 500 object types to read their profiles."""
    from . import ontology_core

    types = db.query(models.ObjectType).filter(models.ObjectType.project_id == project_id).order_by(models.ObjectType.id).all()
    ids = [row.id for row in types]
    profiles: Dict[str, Any] = {}
    for start in range(0, len(ids), 500):
        for profile in db.query(ontology_core.ObjectTypeProfile).filter(
                ontology_core.ObjectTypeProfile.object_type_id.in_(ids[start:start + 500])):
            profiles[profile.object_type_id] = profile
    object_types = []
    for row in types:
        profile = profiles.get(row.id)
        properties = dict(profile.properties) if profile and isinstance(profile.properties, dict) and profile.properties else {
            name: value for name, value in (row.properties or {}).items() if not str(name).startswith("__")}
        object_types.append({"id": row.id, "display_name": row.display_name, "description": row.description, "properties": properties})
    links = db.query(models.LinkType).filter(models.LinkType.project_id == project_id).order_by(models.LinkType.id).all()
    link_types = [{"id": row.id, "display_name": row.display_name, "description": row.description,
                   "source_object_type_id": row.source_object_type_id, "target_object_type_id": row.target_object_type_id,
                   "cardinality": row.cardinality} for row in links]
    return {"object_types": object_types, "link_types": link_types}

"""Ontology packages in the W3C's own vocabularies: OWL 2 classes and properties,
SHACL shapes, written as Turtle or JSON-LD, and read back from either.

I1 and I2 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22.

Why these four standards and not a format of our own
----------------------------------------------------
A package manifest (`ontology_packages`) is portable between projects on this
platform and nowhere else. Another project -- one of ours that was never built here,
or a published vocabulary -- describes its model in OWL and its data rules in SHACL,
because those are the W3C Recommendations for exactly those two jobs:

  * OWL 2 (Recommendation, second edition 11 December 2012) names classes,
    datatype properties with a domain and an XML Schema range, and object
    properties between classes; `owl:FunctionalProperty` and
    `owl:InverseFunctionalProperty` carry a link's cardinality.
  * SHACL Core (Recommendation, 20 July 2017) states what a valid instance looks
    like: `sh:minCount` / `sh:maxCount`, `sh:datatype`, `sh:class`,
    `sh:minInclusive` / `sh:maxInclusive`, `sh:minExclusive` / `sh:maxExclusive`,
    `sh:minLength` / `sh:maxLength`, `sh:pattern` and `sh:in` -- the same nine
    constraints a property here can declare (`required`, `minimum`, `maximum`,
    `exclusive_minimum`, `exclusive_maximum`, `min_length`, `max_length`,
    `pattern`, `enum`).
  * Turtle (Recommendation, 25 February 2014) and JSON-LD are the two RDF
    syntaxes people actually read and write; OWL 2 lists Turtle among its
    syntaxes. RDF/XML (RDF 1.1 XML Syntax, 25 February 2014) is the one syntax
    OWL 2 requires a conformant tool to read, and is read too.

What the mapping keeps, and how
-------------------------------
The standard triples are the interoperable view: a tool that has never heard of
this platform reads the classes, properties, ranges, required-ness, value rules and
link cardinalities from them, and an import of a file that carries nothing else
recovers all of that (`test_ontology_interchange.py` strips everything else and
checks). Some of what a manifest holds has no standard term -- an object type's
icon, an action type's rules. Those travel as annotations in a vocabulary of our
own, `op:`, each item's complete manifest entry as one `rdf:JSON` literal, so an
export read back by this platform is byte-for-byte the manifest that was exported
(same sha256 checksum), while every other reader ignores the annotations as RDF
lets it.

No dependency is added. The Turtle reader is a recursive-descent parser for the
grammar's statements, prefixed names, blank-node property lists, collections and
literals; it is bounded in input size and nesting depth because it reads files a
caller chose.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote

RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
XSD = "http://www.w3.org/2001/XMLSchema#"
SH = "http://www.w3.org/ns/shacl#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
DCT = "http://purl.org/dc/terms/"
# schema.org's loose domain and range, under both of its namespaces (I48).
_INCLUDES = {
    "http://www.w3.org/2000/01/rdf-schema#domain": tuple(base + "domainIncludes" for base in ("http://schema.org/", "https://schema.org/")),
    "http://www.w3.org/2000/01/rdf-schema#range": tuple(base + "rangeIncludes" for base in ("http://schema.org/", "https://schema.org/")),
}
OP = "urn:ontology-platform:vocab:"

PREFIXES: Dict[str, str] = {"rdf": RDF, "rdfs": RDFS, "owl": OWL, "xsd": XSD, "sh": SH, "op": OP}

RDF_TYPE = RDF + "type"
RDF_FIRST = RDF + "first"
RDF_REST = RDF + "rest"
RDF_NIL = RDF + "nil"
RDF_JSON = RDF + "JSON"
RDF_LANG_STRING = RDF + "langString"

MAX_INPUT_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 64

# ---------------------------------------------------------------------------
# Terms
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IRI:
    value: str


@dataclass(frozen=True)
class BNode:
    label: str


@dataclass(frozen=True)
class Literal:
    lexical: str
    datatype: str = XSD + "string"
    language: Optional[str] = None


Term = Union[IRI, BNode, Literal]
Triple = Tuple[Union[IRI, BNode], IRI, Term]


class InterchangeError(ValueError):
    """The text is not something this reader can turn into triples."""


# A nested description used only for writing: a node is a list of (predicate,
# object) pairs, an object being a term, a nested node (`Node`) or a collection.
@dataclass
class Node:
    pairs: List[Tuple[str, Any]]


@dataclass
class Collection:
    items: List[Any]


def _iri(value: str) -> IRI:
    return IRI(value)


def _lit(value: Any) -> Literal:
    if isinstance(value, bool):
        return Literal("true" if value else "false", XSD + "boolean")
    if isinstance(value, int):
        return Literal(str(value), XSD + "integer")
    if isinstance(value, float):
        return Literal(repr(value), XSD + "double")
    return Literal(str(value))


def _json_lit(value: Any) -> Literal:
    return Literal(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False), RDF_JSON)


# ---------------------------------------------------------------------------
# Base types <-> XML Schema datatypes
# ---------------------------------------------------------------------------

_BASE_TO_XSD = {
    "string": "string", "boolean": "boolean", "byte": "byte", "short": "short",
    "integer": "integer", "long": "long", "float": "float", "double": "double",
    "decimal": "decimal", "number": "double", "date": "date", "timestamp": "dateTime",
}
_XSD_TO_BASE = {
    "string": "string", "normalizedString": "string", "token": "string", "anyURI": "string",
    "language": "string", "boolean": "boolean", "byte": "byte", "short": "short",
    "int": "integer", "integer": "integer", "long": "long", "nonNegativeInteger": "integer",
    "positiveInteger": "integer", "nonPositiveInteger": "integer", "negativeInteger": "integer",
    "unsignedInt": "long", "unsignedShort": "integer", "unsignedByte": "short", "unsignedLong": "decimal",
    "float": "float", "double": "double", "decimal": "decimal", "date": "date",
    "dateTime": "timestamp", "dateTimeStamp": "timestamp",
}
_CARDINALITIES = {"ONE_TO_ONE", "ONE_TO_MANY", "MANY_TO_ONE", "MANY_TO_MANY"}


def property_base_type(spec: Any) -> str:
    """The declared base type of a manifest property, in either spelling the platform uses."""
    if not isinstance(spec, dict):
        return "string"
    for key in ("base_type", "type"):
        value = spec.get(key)
        if isinstance(value, str) and value:
            return value
    return "string"


def datatype_for(base_type: str) -> str:
    local = _BASE_TO_XSD.get(base_type)
    return XSD + local if local else RDF_JSON


def base_type_for(datatype: str) -> Optional[str]:
    if datatype.startswith(XSD):
        return _XSD_TO_BASE.get(datatype[len(XSD):])
    if datatype == RDF_JSON:
        return "json"
    if datatype in (RDF_LANG_STRING, RDFS + "Literal"):
        return "string"
    return None


# ---------------------------------------------------------------------------
# Manifest -> description
# ---------------------------------------------------------------------------


def package_base(package_id: str, version: str) -> str:
    return f"urn:ontology-platform:package:{package_id}:{version}:"


class _Hierarchy:
    """The parents a manifest's object types name (I52), and what each type adds to them.

    A type's `properties` is its full list, inherited ones included. A property is the type's
    own when no parent has it with the same definition; a parent named later wins over an
    earlier one. A type is written compactly only when it keeps every property its parents
    have, and no parent is unknown or part of a cycle; otherwise it is written in full, as
    before, and names no parent.
    """

    def __init__(self, object_types: List[Dict[str, Any]]):
        self.by_id = {str(item.get("id", "")): item for item in object_types if isinstance(item, dict)}
        self._own: Dict[str, Dict[str, Any]] = {}
        self._parents: Dict[str, List[str]] = {}
        for type_id in self.by_id:
            self._settle(type_id, ())

    @staticmethod
    def _properties(item: Dict[str, Any]) -> Dict[str, Any]:
        return item.get("properties") if isinstance(item.get("properties"), dict) else {}

    def _settle(self, type_id: str, path: Tuple[str, ...]) -> bool:
        """Whether the type is written compactly; settles its parents first."""
        if type_id in self._own:
            return bool(self._parents.get(type_id))
        item = self.by_id[type_id]
        properties = self._properties(item)
        named = item.get("parents") if isinstance(item.get("parents"), list) else []
        named = [str(parent) for parent in named]
        compact = bool(named) and len(path) < MAX_DEPTH and all(
            parent in self.by_id and parent != type_id and parent not in path for parent in named)
        if compact:
            for parent in named:
                self._settle(parent, path + (type_id,))
            inherited: Dict[str, Any] = {}
            for parent in named:
                inherited.update(self._properties(self.by_id[parent]))
            compact = set(inherited) <= set(properties)
        if not compact:
            self._own[type_id], self._parents[type_id] = properties, []
            return False
        self._own[type_id] = {name: spec for name, spec in properties.items() if inherited.get(name) != spec}
        self._parents[type_id] = named
        return True

    def own(self, type_id: str) -> Dict[str, Any]:
        return self._own.get(type_id, self._properties(self.by_id.get(type_id, {})))

    def parents(self, type_id: str) -> List[str]:
        return self._parents.get(type_id, [])

    def owner(self, type_id: str, name: str) -> str:
        """The type whose class declares the property in the export. The parents of a compact
        type are settled and acyclic, so the walk ends at a type that has it as its own."""
        current, seen = type_id, set()
        while name not in self.own(current) and current not in seen:
            seen.add(current)
            parent = next((parent for parent in reversed(self.parents(current))
                           if name in self._properties(self.by_id[parent])), None)
            if parent is None:
                break
            current = parent
        return current


def inherit_properties(object_types: List[Dict[str, Any]], compact: set) -> None:
    """Rebuild the full property list of each type the export wrote compactly (I52)."""
    by_id = {str(item.get("id", "")): item for item in object_types}
    done: set = set()

    def settle(type_id: str, path: Tuple[str, ...]) -> None:
        if type_id in done or type_id not in compact or type_id in path or len(path) > MAX_DEPTH:
            return
        item = by_id[type_id]
        inherited: Dict[str, Any] = {}
        for parent in item.get("parents") or []:
            if parent in by_id and parent not in path:
                settle(parent, path + (type_id,))
                inherited.update(by_id[parent].get("properties") or {})
        item["properties"] = {**inherited, **(item.get("properties") or {})}
        done.add(type_id)

    for type_id in list(by_id):
        settle(type_id, ())


def _term(base: str, *parts: str) -> str:
    return base + "-".join(parts)


def _link_term(base: str, link_id: str, type_ids: Any) -> str:
    """A link type's IRI: the package base and its id, unless an object type has the same id
    (JSON Schema's `env` property of type `env`, as 107 of SchemaStore's schemas have), when
    one IRI would be both a class and a property and the class would be lost on reading it back
    (I70). Then it is `_link.<id>`. No type or property id starts with `_`, and a reference
    row's IRI is `<type id>.<key>`, so it meets nothing."""
    return base + ("_link." + link_id if link_id in type_ids else link_id)


def _owl_data_range(spec: Dict[str, Any], datatype: str) -> Optional[Node]:
    """A property's enumeration or facets as an OWL 2 data range, or None when it has neither.

    A list's length is how many values it holds, which a data range cannot say: its
    xsd:minLength would bound each value's text, so a list's lengths are left out here."""
    if isinstance(spec.get("enum"), list) and spec["enum"] and all(not isinstance(value, (dict, list)) for value in spec["enum"]):
        return Node([(RDF_TYPE, IRI(RDFS + "Datatype")), (OWL + "oneOf", Collection([_lit(value) for value in spec["enum"]]))])
    facets = []
    for key, facet in (("minimum", "minInclusive"), ("maximum", "maxInclusive"), ("exclusive_minimum", "minExclusive"),
                       ("exclusive_maximum", "maxExclusive"), ("min_length", "minLength"), ("max_length", "maxLength")):
        value = spec.get(key)
        if key in ("min_length", "max_length") and property_base_type(spec) == "array":
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            facets.append(Node([(XSD + facet, _lit(value))]))
    if isinstance(spec.get("pattern"), str) and spec["pattern"] and not spec.get("pattern_flags"):
        facets.append(Node([(XSD + "pattern", Literal(spec["pattern"]))]))
    if not facets:
        return None
    return Node([(RDF_TYPE, IRI(RDFS + "Datatype")), (OWL + "onDatatype", IRI(datatype)),
                 (OWL + "withRestrictions", Collection(facets))])


_PAIR_PREDICATES = {"less_than": "lessThan", "less_than_or_equals": "lessThanOrEquals", "equals": "equals", "disjoint": "disjoint"}


def manifest_to_nodes(manifest: Dict[str, Any], *, package_id: str, version: str) -> Tuple[str, Dict[str, Node]]:
    """Describe a package manifest as OWL classes and properties plus SHACL shapes.

    Returns the package's base IRI and one `Node` per subject, keyed by IRI.
    """
    base = package_base(package_id, version)
    nodes: Dict[str, Node] = {}
    object_types = [item for item in manifest.get("object_types") or [] if isinstance(item, dict)]
    link_types = [item for item in manifest.get("link_types") or [] if isinstance(item, dict)]
    action_types = [item for item in manifest.get("action_types") or [] if isinstance(item, dict)]
    rest = {key: value for key, value in manifest.items() if key not in {"object_types", "link_types", "action_types"}}

    ontology_pairs: List[Tuple[str, Any]] = [
        (RDF_TYPE, IRI(OWL + "Ontology")),
        (OWL + "versionInfo", Literal(version)),
        (RDFS + "label", Literal(package_id)),
        (OP + "manifest", _json_lit(rest)),
    ]
    licence_text = str(manifest.get("license") or "").strip()
    if licence_text:
        # In Dublin Core's term (I44), for a reader that does not know op:manifest.
        writable = re.match(r"^https?://[^\s<>\"{}|\\^`]+$", licence_text)
        ontology_pairs.append((DCT + "license", IRI(licence_text) if writable else Literal(licence_text)))
    for dependency in manifest.get("dependencies") or []:
        if isinstance(dependency, dict) and dependency.get("package_id") and dependency.get("version"):
            ontology_pairs.append((OWL + "imports", IRI(package_base(str(dependency["package_id"]), str(dependency["version"])).rstrip(":"))))
    nodes[base.rstrip(":")] = Node(ontology_pairs)
    dependency_versions = {str(dependency["package_id"]): str(dependency["version"])
                           for dependency in manifest.get("dependencies") or []
                           if isinstance(dependency, dict) and dependency.get("package_id") and dependency.get("version")}

    def type_iri(reference: Any) -> str:
        # A dependency's type, `<package_id>:<type_id>` (I22), is that package version's IRI for it.
        text = str(reference or "")
        if ":" in text:
            dependency, type_id = text.rsplit(":", 1)
            if dependency in dependency_versions:
                return package_base(dependency, dependency_versions[dependency]) + type_id
        return _term(base, text)

    type_ids = {str(item.get("id", "")) for item in object_types}
    links_from: Dict[str, List[Dict[str, Any]]] = {}
    for link in link_types:
        links_from.setdefault(str(link.get("source_object_type_id")), []).append(link)
    hierarchy = _Hierarchy(object_types)
    for position, item in enumerate(object_types):
        type_id = str(item.get("id", ""))
        class_iri = _term(base, type_id)
        class_pairs: List[Tuple[str, Any]] = [
            (RDF_TYPE, IRI(OWL + "Class")),
            (RDF_TYPE, IRI(SH + "NodeShape")),
            (RDFS + "label", Literal(str(item.get("display_name") or type_id))),
        ]
        if item.get("description"):
            class_pairs.append((RDFS + "comment", Literal(str(item["description"]))))
        if item.get("primary_key"):
            class_pairs.append((OP + "primaryKey", Literal(str(item["primary_key"]))))
        properties = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        own_properties = hierarchy.own(type_id)
        compact = bool(hierarchy.parents(type_id))
        if compact:
            # Stated once, on the class that declares it (I52): the class names its parents and
            # writes only what it adds or changes, and a reader inherits the rest.
            for parent in hierarchy.parents(type_id):
                class_pairs.append((RDFS + "subClassOf", IRI(_term(base, parent))))
            class_pairs.append((OP + "inheritsProperties", _lit(True)))

        def declared(name: str) -> str:
            return _term(base, hierarchy.owner(type_id, name), name)
        if item.get("primary_key") in properties:
            # The same key in OWL 2's own terms (I36), for a reader that does not know op:.
            class_pairs.append((OWL + "hasKey", Collection([IRI(declared(str(item["primary_key"])))])))
        for name in sorted(own_properties):
            spec = properties[name] if isinstance(properties[name], dict) else {}
            prop_iri = _term(base, type_id, name)
            base_type = property_base_type(spec)
            datatype = datatype_for(base_type)
            prop_pairs: List[Tuple[str, Any]] = [
                (RDF_TYPE, IRI(OWL + "DatatypeProperty")),
                (RDFS + "label", Literal(str(spec.get("display_name") or name))),
                (RDFS + "domain", IRI(class_iri)),
                (RDFS + "range", IRI(datatype)),
                (OP + "baseType", Literal(base_type)),
            ]
            if spec.get("description"):
                prop_pairs.append((RDFS + "comment", Literal(str(spec["description"]))))
            restricted = _owl_data_range(spec, datatype)
            if restricted is not None:
                # The value rules as an OWL 2 data range too (I39), for a reader of OWL alone.
                # A second rdfs:range intersects with the first, so the plain datatype stays.
                prop_pairs.append((RDFS + "range", restricted))
            if base_type != "array":
                # The same facts the shape below states, in OWL's own terms, for tools that read
                # OWL and not SHACL (I30): one value at most, and at least one if required.
                prop_pairs.append((RDF_TYPE, IRI(OWL + "FunctionalProperty")))
            if str(spec.get("status", "")).lower() == "archived":
                # OWL 2's own word for a term kept only for old data (I45).
                prop_pairs.append((OWL + "deprecated", _lit(True)))
            if spec.get("unique"):
                # No two individuals share a value (I38), in OWL's terms and in SHACL's.
                prop_pairs.append((RDF_TYPE, IRI(OWL + "InverseFunctionalProperty")))
                nodes[prop_iri + "-unique"] = Node([
                    (RDF_TYPE, IRI(SH + "NodeShape")), (SH + "targetObjectsOf", IRI(prop_iri)),
                    (SH + "property", Node([(SH + "path", Node([(SH + "inversePath", IRI(prop_iri))])),
                                            (SH + "maxCount", _lit(1))]))])
            nodes[prop_iri] = Node(prop_pairs)
            if spec.get("required") and str(spec.get("status", "")).lower() != "archived":
                class_pairs.append((RDFS + "subClassOf", Node([(RDF_TYPE, IRI(OWL + "Restriction")), (OWL + "onProperty", IRI(prop_iri)),
                                                               (OWL + "minCardinality", Literal("1", XSD + "nonNegativeInteger"))])))
            shape: List[Tuple[str, Any]] = [(SH + "path", IRI(prop_iri)), (SH + "datatype", IRI(datatype))]
            archived = str(spec.get("status", "")).lower() == "archived"
            is_list = base_type == "array"
            # A list's length is how many values it holds, which SHACL counts with sh:minCount and
            # sh:maxCount; sh:minLength would test each value's text instead (I41).
            # sh:minCount also means the value must be present, so an optional list's least length
            # has no SHACL form; op:item carries it.
            required_here = bool(spec.get("required")) and not archived
            least = int(spec["min_length"]) if is_list and required_here and isinstance(spec.get("min_length"), int) \
                and spec["min_length"] > 1 else 0
            if required_here:
                shape.append((SH + "minCount", _lit(max(least, 1))))
            if not is_list:
                shape.append((SH + "maxCount", _lit(1)))
            elif isinstance(spec.get("max_length"), int) and spec["max_length"] > 1:
                shape.append((SH + "maxCount", _lit(int(spec["max_length"]))))
            for key, predicate in (("minimum", "minInclusive"), ("maximum", "maxInclusive"),
                                   ("exclusive_minimum", "minExclusive"), ("exclusive_maximum", "maxExclusive"),
                                   *(() if is_list else (("min_length", "minLength"), ("max_length", "maxLength")))):
                value = spec.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    shape.append((SH + predicate, _lit(value)))
            if isinstance(spec.get("pattern"), str) and spec["pattern"]:
                shape.append((SH + "pattern", Literal(spec["pattern"])))
                if isinstance(spec.get("pattern_flags"), str) and spec["pattern_flags"]:
                    shape.append((SH + "flags", Literal(spec["pattern_flags"])))
            if isinstance(spec.get("enum"), list) and spec["enum"]:
                shape.append((SH + "in", Collection([_lit(value) if not isinstance(value, (dict, list)) else _json_lit(value) for value in spec["enum"]])))
            for key in ("less_than", "less_than_or_equals", "equals", "disjoint"):
                # A rule against another property of the class (I33), as SHACL's property pair
                # constraints: the object is that property's IRI.
                other = spec.get(key)
                if isinstance(other, str) and other in properties:
                    shape.append((SH + _PAIR_PREDICATES[key], IRI(declared(other))))
            if archived:
                shape.append((SH + "deactivated", _lit(True)))
            class_pairs.append((SH + "property", Node(shape)))
        for link in links_from.get(type_id, []):
            cardinality = str(link.get("cardinality") or "MANY_TO_MANY")
            link_shape: List[Tuple[str, Any]] = [
                (SH + "path", IRI(_link_term(base, str(link.get("id", "")), type_ids))),
                (SH + "class", IRI(type_iri(link.get("target_object_type_id", "")))),
            ]
            if cardinality in {"MANY_TO_ONE", "ONE_TO_ONE"}:
                link_shape.append((SH + "maxCount", _lit(1)))
            class_pairs.append((SH + "property", Node(link_shape)))
        class_pairs.append((OP + "position", _lit(position)))
        class_pairs.append((OP + "item", _json_lit({**item, "properties": own_properties} if compact else item)))
        nodes[class_iri] = Node(class_pairs)

    for position, link in enumerate(link_types):
        link_iri = _link_term(base, str(link.get("id", "")), type_ids)
        cardinality = str(link.get("cardinality") or "MANY_TO_MANY")
        pairs: List[Tuple[str, Any]] = [
            (RDF_TYPE, IRI(OWL + "ObjectProperty")),
            (RDFS + "label", Literal(str(link.get("display_name") or link.get("id", "")))),
            (RDFS + "domain", IRI(type_iri(link.get("source_object_type_id", "")))),
            (RDFS + "range", IRI(type_iri(link.get("target_object_type_id", "")))),
        ]
        if cardinality in {"MANY_TO_ONE", "ONE_TO_ONE"}:
            pairs.append((RDF_TYPE, IRI(OWL + "FunctionalProperty")))
        if cardinality in {"ONE_TO_MANY", "ONE_TO_ONE"}:
            pairs.append((RDF_TYPE, IRI(OWL + "InverseFunctionalProperty")))
        if link.get("description"):
            pairs.append((RDFS + "comment", Literal(str(link["description"]))))
        pairs.append((OP + "position", _lit(position)))
        pairs.append((OP + "item", _json_lit(link)))
        nodes[link_iri] = Node(pairs)

    for position, action in enumerate(action_types):
        action_iri = _term(base, "action", str(action.get("id", "")))
        pairs = [
            (RDF_TYPE, IRI(OP + "ActionType")),
            (RDFS + "label", Literal(str(action.get("display_name") or action.get("id", "")))),
        ]
        if action.get("description"):
            pairs.append((RDFS + "comment", Literal(str(action["description"]))))
        pairs.append((OP + "position", _lit(position)))
        pairs.append((OP + "item", _json_lit(action)))
        nodes[action_iri] = Node(pairs)

    # Reference data (I24) as OWL 2 named individuals with data property assertions, so another
    # tool sees the rows, not only this platform's `op:manifest` annotation, which still carries
    # them for an exact round trip.
    keys = {str(item.get("id")): item.get("primary_key") or (item.get("profile") or {}).get("primary_key")
            for item in object_types}
    declared = {str(item.get("id")): set((item.get("properties") or {}) if isinstance(item.get("properties"), dict) else {})
                for item in object_types}
    for block in manifest.get("reference_data") or []:
        if not isinstance(block, dict):
            continue
        type_id = str(block.get("object_type_id") or "")
        key = keys.get(type_id)
        if not key or type_id not in declared:
            continue
        for row in block.get("rows") or []:
            if not isinstance(row, dict) or row.get(key) in (None, ""):
                continue
            pairs = [(RDF_TYPE, IRI(OWL + "NamedIndividual")), (RDF_TYPE, IRI(_term(base, type_id)))]
            for name in sorted(row):
                value = row[name]
                if name in declared[type_id] and value is not None:
                    pairs.append((_term(base, type_id, name), _json_lit(value) if isinstance(value, (dict, list)) else _lit(value)))
            nodes[base + type_id + "." + quote(str(row[key]), safe="")] = Node(pairs)
    return base, nodes


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

_PN_LOCAL = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")


_WRITE_ESCAPES = {ord("\\"): "\\\\", ord('"'): '\\"', ord("\n"): "\\n", ord("\r"): "\\r", ord("\t"): "\\t"}
_WRITE_ESCAPES.update({code: f"\\u{code:04X}" for code in range(0x20) if code not in _WRITE_ESCAPES})


def _escape(text: str) -> str:
    return text.translate(_WRITE_ESCAPES)


class _Names:
    def __init__(self, prefixes: Dict[str, str]):
        self.prefixes = prefixes
        self._written: Dict[str, str] = {}

    def iri(self, value: str) -> str:
        written = self._written.get(value)
        if written is None:
            written = self._written[value] = self._iri(value)
        return written

    def _iri(self, value: str) -> str:
        if value == RDF_TYPE:
            return "a"
        for prefix, namespace in self.prefixes.items():
            if value.startswith(namespace):
                local = value[len(namespace):]
                if _PN_LOCAL.match(local):
                    return f"{prefix}:{local}"
        if any(char in value for char in '<>"{}|^`\\ '):
            raise InterchangeError(f"IRI cannot be written: {value!r}")
        return f"<{value}>"


def _turtle_object(names: _Names, value: Any, indent: str) -> str:
    if isinstance(value, IRI):
        text = names.iri(value.value)
        return "rdf:type" if text == "a" else text
    if isinstance(value, Literal):
        quoted = f'"{_escape(value.lexical)}"'
        if value.language:
            return f"{quoted}@{value.language}"
        if value.datatype == XSD + "string":
            return quoted
        if value.datatype == XSD + "integer" and re.fullmatch(r"-?\d+", value.lexical):
            return value.lexical
        if value.datatype == XSD + "boolean" and value.lexical in ("true", "false"):
            return value.lexical
        return f"{quoted}^^{names.iri(value.datatype)}"
    if isinstance(value, Node):
        inner = indent + "    "
        body = _turtle_pairs(names, value.pairs, inner)
        return f"[\n{inner}{body}\n{indent}]"
    if isinstance(value, Collection):
        return "(" + " ".join(_turtle_object(names, item, indent) for item in value.items) + ")"
    raise InterchangeError(f"Unsupported value {value!r}")


def _turtle_pairs(names: _Names, pairs: Sequence[Tuple[str, Any]], indent: str) -> str:
    grouped: Dict[str, List[Any]] = {}
    order: List[str] = []
    for predicate, value in pairs:
        if predicate not in grouped:
            grouped[predicate] = []
            order.append(predicate)
        grouped[predicate].append(value)
    parts = []
    for predicate in order:
        objects = ", ".join(_turtle_object(names, value, indent) for value in grouped[predicate])
        parts.append(f"{names.iri(predicate)} {objects}")
    return f" ;\n{indent}".join(parts)


def to_turtle(nodes: Dict[str, Node], prefixes: Optional[Dict[str, str]] = None, base: Optional[str] = None) -> str:
    table = dict(PREFIXES)
    if base:
        table["pkg"] = base
    table.update(prefixes or {})
    names = _Names(table)
    lines = [f"@prefix {prefix}: <{namespace}> ." for prefix, namespace in sorted(table.items())]
    lines.append("")
    for subject in sorted(nodes):
        body = _turtle_pairs(names, nodes[subject].pairs, "    ")
        lines.append(f"{names.iri(subject)}\n    {body} .\n")
    return "\n".join(lines)


def _jsonld_value(value: Any) -> Any:
    if isinstance(value, IRI):
        return {"@id": value.value}
    if isinstance(value, Literal):
        if value.language:
            return {"@value": value.lexical, "@language": value.language}
        if value.datatype == XSD + "string":
            return value.lexical
        if value.datatype == RDF_JSON:
            return {"@value": json.loads(value.lexical), "@type": "@json"}
        return {"@value": value.lexical, "@type": value.datatype}
    if isinstance(value, Node):
        return _jsonld_node(value.pairs)
    if isinstance(value, Collection):
        return {"@list": [_jsonld_value(item) for item in value.items]}
    raise InterchangeError(f"Unsupported value {value!r}")


def _jsonld_node(pairs: Sequence[Tuple[str, Any]], subject: Optional[str] = None) -> Dict[str, Any]:
    node: Dict[str, Any] = {}
    if subject is not None:
        node["@id"] = subject
    for predicate, value in pairs:
        if predicate == RDF_TYPE and isinstance(value, IRI):
            node.setdefault("@type", []).append(value.value)
            continue
        node.setdefault(predicate, []).append(_jsonld_value(value))
    return node


def to_jsonld(nodes: Dict[str, Node], base: Optional[str] = None) -> str:
    """JSON-LD with an inline context of the standard prefixes, so any JSON-LD processor reads
    it as is and IRIs are written as `owl:Class` rather than in full (I43): the expanded form
    was four times the Turtle export, so a model of a few hundred classes passed the 5 MB
    import limit as JSON-LD alone."""
    prefixes = {**PREFIXES, "skos": SKOS, **({"pkg": base} if base else {})}
    ordered = sorted(prefixes.items(), key=lambda item: -len(item[1]))

    def compact(iri: str) -> str:
        for prefix, namespace in ordered:
            if iri.startswith(namespace) and len(iri) > len(namespace) and not iri[len(namespace):].startswith("//"):
                return f"{prefix}:{iri[len(namespace):]}"
        return iri

    def walk(value: Any, in_value_object: bool = False) -> Any:
        if isinstance(value, list):
            return [walk(item) for item in value]
        if not isinstance(value, dict):
            return value
        is_value = "@value" in value
        out: Dict[str, Any] = {}
        for key, item in value.items():
            if key == "@id" and isinstance(item, str):
                out[key] = compact(item)
            elif key == "@type":
                if is_value:
                    out[key] = item if item == "@json" else compact(str(item))
                else:
                    out[key] = [compact(str(entry)) for entry in item] if isinstance(item, list) else compact(str(item))
            elif key.startswith("@"):
                out[key] = item if key in ("@value", "@language") else walk(item)
            else:
                out[compact(key)] = walk(item)
        return out

    graph = [walk(_jsonld_node(nodes[subject].pairs, subject)) for subject in sorted(nodes)]
    return json.dumps({"@context": dict(sorted(prefixes.items())), "@graph": graph}, indent=1, sort_keys=True,
                      ensure_ascii=False) + "\n"


def export_manifest(manifest: Dict[str, Any], *, package_id: str, version: str, fmt: str) -> str:
    base, nodes = manifest_to_nodes(manifest, package_id=package_id, version=version)
    if fmt == "turtle":
        return to_turtle(nodes, base=base)
    if fmt == "jsonld":
        return to_jsonld(nodes, base=base)
    if fmt == "rdfxml":
        return to_rdfxml(_TurtleParser(to_turtle(nodes, base=base)).parse(), base=base)
    raise InterchangeError("format must be 'turtle', 'jsonld' or 'rdfxml'")


def _record_id(iri: str) -> str:
    """A record's id: the IRI's local name, and for an object this platform exported (I59)
    the object id it was written from, percent-decoding undone."""
    if iri.startswith("urn:ontology-platform:package:") and ":object#" in iri:
        from urllib.parse import unquote

        return unquote(iri.split(":object#", 1)[1])
    return local_name(iri)


def _fits_datatype(value: Any, base_type: str) -> bool:
    import math

    if base_type == "boolean":
        return isinstance(value, bool)
    if base_type in ("byte", "short", "integer", "long"):
        return isinstance(value, int) and not isinstance(value, bool)
    if base_type in ("float", "double", "decimal", "number"):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if base_type == "date":
        return isinstance(value, str) and bool(re.match(r"^-?\d{4,}-\d{2}-\d{2}$", value))
    if base_type == "timestamp":
        return isinstance(value, str) and bool(re.match(r"^-?\d{4,}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$", value))
    return True


def object_iri(package_id: str, version: str, object_id: str) -> str:
    """An installed object's IRI in its package's data (I59). Its local name, after the `#`, is
    the object id, so the records reader gives the same id back."""
    from urllib.parse import quote

    return f"{package_base(package_id, version)}object#{quote(object_id, safe=":/@!$&'()*+,;=._~-")}"


def export_objects(manifest: Dict[str, Any], *, package_id: str, version: str, namespace: str,
                   objects: List[Tuple[str, str, Dict[str, Any]]], links: List[Tuple[str, str, str]], fmt: str) -> str:
    """Objects of an installed package as RDF individuals of its classes (I59).

    `objects` is (object id, installed type id, properties) and `links` (installed link type id,
    source id, target id). Each object is an individual of its type's class, each declared
    property a statement with the property's datatype, under the IRI the model's export gives
    the property, and each link a statement of the link's property. The model's export and this
    one together are what another RDF tool, or this platform's records reader, needs.
    """
    base = package_base(package_id, version)
    object_types = [item for item in manifest.get("object_types") or [] if isinstance(item, dict)]
    object_type_ids = {str(item.get("id", "")) for item in object_types}
    by_type = {str(item.get("id")): item for item in object_types}
    hierarchy = _Hierarchy(object_types)
    prefix = f"{namespace}__"
    nodes: Dict[str, Node] = {}
    for object_id, installed_type, properties in objects:
        type_id = installed_type[len(prefix):] if installed_type.startswith(prefix) else installed_type
        item = by_type.get(type_id)
        if item is None:
            continue
        declared = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        pairs: List[Tuple[str, Any]] = [(RDF_TYPE, IRI(_term(base, type_id)))]
        for name in sorted(properties or {}):
            if name not in declared or str(name).startswith("__"):
                continue
            base_type = property_base_type(declared[name])
            predicate = _term(base, hierarchy.owner(type_id, name), name)
            value = properties[name]
            if value is None:
                continue
            if base_type in ("json", "array"):
                # The model's export gives these rdf:JSON, and one JSON value keeps a list whole,
                # a list of one and an empty list included.
                pairs.append((predicate, _json_lit(value)))
            elif _fits_datatype(value, base_type):
                if isinstance(value, bool):
                    pairs.append((predicate, _lit(value)))
                elif base_type == "decimal" and isinstance(value, float):
                    from decimal import Decimal

                    pairs.append((predicate, Literal(format(Decimal(repr(value)), "f"), datatype_for(base_type))))
                elif base_type == "string":
                    pairs.append((predicate, Literal(str(value))))
                else:
                    pairs.append((predicate, Literal(str(value), datatype_for(base_type))))
            else:
                # A stored value its type does not allow is kept as text, not written as a
                # literal of the datatype that other tools would reject.
                pairs.append((predicate, Literal(str(value))))
        nodes[object_iri(package_id, version, object_id)] = Node(pairs)
    for link_type, source, target in links:
        link_id = link_type[len(prefix):] if link_type.startswith(prefix) else link_type
        subject = object_iri(package_id, version, source)
        if subject in nodes:
            nodes[subject].pairs.append((_link_term(base, link_id, object_type_ids), IRI(object_iri(package_id, version, target))))
    if fmt == "turtle":
        return to_turtle(nodes, base=base)
    if fmt == "jsonld":
        return to_jsonld(nodes, base=base)
    if fmt == "rdfxml":
        return to_rdfxml(_TurtleParser(to_turtle(nodes, base=base)).parse(), base=base)
    raise InterchangeError("format must be 'turtle', 'jsonld' or 'rdfxml'")


_NCNAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")


def to_rdfxml(triples: List[Triple], *, base: Optional[str] = None) -> str:
    """RDF/XML, the syntax every OWL 2 tool must read (I42).

    Each subject is one `rdf:Description`, a blank node named by `rdf:nodeID`, and each
    statement one property element: `rdf:resource` or `rdf:nodeID` for a node, text with
    `rdf:datatype` or `xml:lang` for a literal. Lists stay as their rdf:first and rdf:rest
    statements, which every reader takes. A predicate whose name cannot be an XML element
    name cannot be written in this syntax, and is refused."""
    from xml.sax.saxutils import escape, quoteattr

    namespaces = dict(PREFIXES)
    namespaces["skos"] = SKOS
    if base:
        namespaces["pkg"] = base
    by_namespace = sorted(namespaces.items(), key=lambda item: -len(item[1]))

    def qname(iri: str) -> str:
        for prefix, namespace in by_namespace:
            if iri.startswith(namespace) and _NCNAME.match(iri[len(namespace):]):
                return f"{prefix}:{iri[len(namespace):]}"
        cut = max(iri.rfind("#"), iri.rfind("/"))
        local = iri[cut + 1:]
        if cut < 0 or not _NCNAME.match(local):
            raise InterchangeError(f"The predicate {iri} cannot be written as RDF/XML")
        prefix = f"ns{len(namespaces)}"
        namespaces[prefix] = iri[:cut + 1]
        by_namespace.insert(0, (prefix, iri[:cut + 1]))
        return f"{prefix}:{local}"

    def node_attribute(term: Any, kind: str) -> str:
        if isinstance(term, BNode):
            return f"rdf:nodeID={quoteattr(re.sub(r'[^A-Za-z0-9_]', '_', 'b' + term.label))}"
        return f"rdf:{kind}={quoteattr(term.value)}"

    subjects: Dict[Any, List[Tuple[IRI, Term]]] = {}
    for subject, predicate, value in triples:
        subjects.setdefault(subject, []).append((predicate, value))
    body: List[str] = []
    for subject, statements in subjects.items():
        body.append(f"  <rdf:Description {node_attribute(subject, 'about')}>")
        for predicate, value in statements:
            name = qname(predicate.value)
            if isinstance(value, Literal):
                if value.language:
                    extra = f" xml:lang={quoteattr(value.language)}"
                elif value.datatype and value.datatype != XSD + "string":
                    extra = f" rdf:datatype={quoteattr(value.datatype)}"
                else:
                    extra = ""
                if _XML_FORBIDDEN.search(value.lexical):
                    raise InterchangeError("A value holds a control character, which XML 1.0 cannot carry; "
                                           "export this version as Turtle or JSON-LD instead")
                body.append(f"    <{name}{extra}>{escape(value.lexical)}</{name}>")
            else:
                body.append(f"    <{name} {node_attribute(value, 'resource')}/>")
        body.append("  </rdf:Description>")
    declarations = " ".join(f"xmlns:{prefix}={quoteattr(namespace)}" for prefix, namespace in sorted(namespaces.items()))
    return '<?xml version="1.0" encoding="utf-8"?>\n' + f"<rdf:RDF {declarations}>\n" + "\n".join(body) + "\n</rdf:RDF>\n"


# ---------------------------------------------------------------------------
# Turtle reader
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<ws>[ \t\r\n]+|\#[^\r\n]*)
  | (?P<iri><[^<>"{}|^`\\\x00-\x20]*>)
  | (?P<long>\"\"\"(?:[^"\\]|\\.|"(?!""))*\"\"\"|'''(?:[^'\\]|\\.|'(?!''))*''')
  | (?P<string>"(?:[^"\\\r\n]|\\.)*"|'(?:[^'\\\r\n]|\\.)*')
  | (?P<directive>@prefix\b|@base\b)
  | (?P<lang>@[A-Za-z]+(?:-[A-Za-z0-9]+)*)
  | (?P<dtype>\^\^)
  | (?P<number>[+-]?(?:\d+\.\d*[eE][+-]?\d+|\.\d+[eE][+-]?\d+|\d+[eE][+-]?\d+|\d*\.\d+|\d+))
  | (?P<bnode>_:[A-Za-z0-9_](?:[A-Za-z0-9_.\-]*[A-Za-z0-9_\-])?)
  | (?P<pname>(?:[A-Za-z](?:[A-Za-z0-9_.\-]*[A-Za-z0-9_\-])?)?:(?:[A-Za-z0-9_:](?:[A-Za-z0-9_.:\-]*[A-Za-z0-9_:\-])?)?)
  | (?P<keyword>@prefix|@base|PREFIX\b|BASE\b|prefix\b|base\b|true\b|false\b|a\b)
  | (?P<punct>[\[\]\(\);,.])
""", re.X)

_ESCAPES = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f", '"': '"', "'": "'", "\\": "\\"}


def _unescape(text: str) -> str:
    out = []
    index = 0
    while index < len(text):
        char = text[index]
        if char != "\\":
            out.append(char)
            index += 1
            continue
        nxt = text[index + 1:index + 2]
        if nxt in _ESCAPES:
            out.append(_ESCAPES[nxt])
            index += 2
        elif nxt == "u":
            out.append(chr(int(text[index + 2:index + 6], 16)))
            index += 6
        elif nxt == "U":
            out.append(chr(int(text[index + 2:index + 10], 16)))
            index += 10
        else:
            raise InterchangeError(f"Unknown escape \\{nxt}")
    return "".join(out)


def _tokens(text: str) -> List[Tuple[str, str]]:
    tokens = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match:
            line = text.count("\n", 0, position) + 1
            raise InterchangeError(f"Turtle syntax error on line {line}: {text[position:position + 30]!r}")
        kind = match.lastgroup or ""
        value = match.group(kind)
        position = match.end()
        if kind == "ws":
            continue
        if kind == "directive" or (kind == "pname" and value in ("a",)):
            kind = "keyword"
        tokens.append((kind, value))
    return tokens


class _TurtleParser:
    def __init__(self, text: str):
        self.tokens = _tokens(text)
        self.index = 0
        self.prefixes: Dict[str, str] = {}
        self.base = ""
        self.triples: List[Triple] = []
        self.blank = 0

    def peek(self) -> Tuple[str, str]:
        return self.tokens[self.index] if self.index < len(self.tokens) else ("eof", "")

    def take(self) -> Tuple[str, str]:
        token = self.peek()
        self.index += 1
        return token

    def expect(self, value: str) -> None:
        kind, got = self.take()
        if got != value:
            raise InterchangeError(f"Expected {value!r}, found {got or 'end of input'!r}")

    def fresh(self) -> BNode:
        self.blank += 1
        return BNode(f"b{self.blank}")

    def parse(self) -> List[Triple]:
        while self.peek()[0] != "eof":
            kind, value = self.peek()
            if kind == "keyword" and value.lower() in ("@prefix", "prefix"):
                self.take()
                name_kind, name = self.take()
                if name_kind != "pname" or not name.endswith(":"):
                    raise InterchangeError(f"Bad prefix name {name!r}")
                iri_kind, iri = self.take()
                if iri_kind != "iri":
                    raise InterchangeError("A prefix needs an IRI")
                self.prefixes[name[:-1]] = self.resolve(_unescape(iri[1:-1]))
                if value == "@prefix":
                    self.expect(".")
            elif kind == "keyword" and value.lower() in ("@base", "base"):
                self.take()
                iri_kind, iri = self.take()
                if iri_kind != "iri":
                    raise InterchangeError("A base needs an IRI")
                self.base = self.resolve(_unescape(iri[1:-1]))
                if value == "@base":
                    self.expect(".")
            else:
                self.statement()
        return self.triples

    def resolve(self, iri: str) -> str:
        return resolve_iri(self.base, iri) if self.base else iri

    def statement(self) -> None:
        kind, _ = self.peek()
        if kind == "punct" and self.peek()[1] == "[":
            subject = self.blank_node_property_list(0)
            if self.peek()[1] != ".":
                self.predicate_object_list(subject, 0)
        else:
            subject = self.subject()
            self.predicate_object_list(subject, 0)
        self.expect(".")

    def subject(self) -> Union[IRI, BNode]:
        kind, value = self.peek()
        if kind == "punct" and value == "(":
            node = self.collection(0)
            if isinstance(node, Literal):
                raise InterchangeError("A literal cannot be a subject")
            return node  # type: ignore[return-value]
        term = self.term()
        if isinstance(term, Literal):
            raise InterchangeError("A literal cannot be a subject")
        return term

    def term(self) -> Term:
        kind, value = self.take()
        if kind == "iri":
            return IRI(self.resolve(_unescape(value[1:-1])))
        if kind == "pname":
            prefix, _, local = value.partition(":")
            if prefix not in self.prefixes:
                raise InterchangeError(f"Undeclared prefix {prefix!r}")
            return IRI(self.prefixes[prefix] + re.sub(r"\\(.)", r"\1", local))
        if kind == "bnode":
            return BNode("u" + value[2:])
        if kind in ("string", "long"):
            body = value[3:-3] if kind == "long" else value[1:-1]
            lexical = _unescape(body)
            next_kind, next_value = self.peek()
            if next_kind == "lang":
                self.take()
                return Literal(lexical, RDF_LANG_STRING, next_value[1:].lower())
            if next_kind == "dtype":
                self.take()
                datatype = self.term()
                if not isinstance(datatype, IRI):
                    raise InterchangeError("A datatype must be an IRI")
                return Literal(lexical, datatype.value)
            return Literal(lexical)
        if kind == "number":
            if re.fullmatch(r"[+-]?\d+", value):
                return Literal(value, XSD + "integer")
            if "e" in value.lower():
                return Literal(value, XSD + "double")
            return Literal(value, XSD + "decimal")
        if kind == "keyword" and value in ("true", "false"):
            return Literal(value, XSD + "boolean")
        if kind == "keyword" and value == "a":
            return IRI(RDF_TYPE)
        raise InterchangeError(f"Unexpected {value or 'end of input'!r}")

    def predicate_object_list(self, subject: Union[IRI, BNode], depth: int) -> None:
        while True:
            predicate = self.term()
            if not isinstance(predicate, IRI):
                raise InterchangeError("A predicate must be an IRI")
            while True:
                obj = self.object(depth)
                self.triples.append((subject, predicate, obj))
                if self.peek()[1] == ",":
                    self.take()
                    continue
                break
            if self.peek()[1] != ";":
                return
            while self.peek()[1] == ";":
                self.take()
            if self.peek()[1] in (".", "]"):
                return

    def object(self, depth: int) -> Term:
        if depth > MAX_DEPTH:
            raise InterchangeError("Nesting is too deep")
        value = self.peek()[1]
        if self.peek()[0] == "punct" and value == "[":
            return self.blank_node_property_list(depth + 1)
        if self.peek()[0] == "punct" and value == "(":
            return self.collection(depth + 1)
        return self.term()

    def blank_node_property_list(self, depth: int) -> BNode:
        if depth > MAX_DEPTH:
            raise InterchangeError("Nesting is too deep")
        self.expect("[")
        node = self.fresh()
        if self.peek()[1] != "]":
            self.predicate_object_list(node, depth)
        self.expect("]")
        return node

    def collection(self, depth: int) -> Union[IRI, BNode]:
        self.expect("(")
        items: List[Term] = []
        while self.peek()[1] != ")":
            if self.peek()[0] == "eof":
                raise InterchangeError("Unclosed collection")
            items.append(self.object(depth))
        self.take()
        if not items:
            return IRI(RDF_NIL)
        head = self.fresh()
        current = head
        for position, item in enumerate(items):
            self.triples.append((current, IRI(RDF_FIRST), item))
            if position == len(items) - 1:
                self.triples.append((current, IRI(RDF_REST), IRI(RDF_NIL)))
            else:
                following = self.fresh()
                self.triples.append((current, IRI(RDF_REST), following))
                current = following
        return head


def parse_turtle(text: str) -> List[Triple]:
    if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        raise InterchangeError("Input is larger than 5 MB")
    return _TurtleParser(text).parse()


# ---------------------------------------------------------------------------
# JSON-LD reader (expanded form, plus a context of prefixes and plain terms)
# ---------------------------------------------------------------------------


# Remote contexts this reader knows without fetching them (I53). schema.org's published context
# (https://schema.org/docs/jsonldcontext.json) sets "@vocab" to "http://schema.org/".
_KNOWN_CONTEXTS: Dict[str, Dict[str, Any]] = {
    address: {"@vocab": "http://schema.org/", "schema": "http://schema.org/", "id": "@id", "type": "@type"}
    for address in ("https://schema.org", "http://schema.org", "https://schema.org/docs/jsonldcontext.json",
                    "http://schema.org/docs/jsonldcontext.json", "https://schema.org/docs/jsonldcontext.jsonld")
}


_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_IRI_PARTS = re.compile(r"^(?:([^:/?#]+):)?(?://([^/?#]*))?([^?#]*)(?:\?([^#]*))?(?:#(.*))?$", re.S)


def _remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4, walked with an index rather than by copying the rest of the path
    at each step, which a long crafted IRI turned into minutes of CPU. Each output entry is a
    segment with its leading slash, so removing the last segment is one pop."""
    if "." not in path:
        return path
    output: List[str] = []
    i, n = 0, len(path)
    while i < n:
        if path.startswith("../", i):
            i += 3
        elif path.startswith("./", i):
            i += 2
        elif path.startswith("/./", i):
            i += 2
        elif path.startswith("/.", i) and i + 2 == n:
            i += 1
            path, n = path[:i] + "/", i + 1  # "/." at the end becomes "/"; only at the end, so once
        elif path.startswith("/../", i):
            i += 3
            if output:
                output.pop()
        elif path.startswith("/..", i) and i + 3 == n:
            if output:
                output.pop()
            path, n, i = "/", 1, 0  # likewise once, at the end
        elif n - i <= 2 and path[i:] in (".", ".."):
            i = n
        else:
            end = path.find("/", i + 1 if path[i] == "/" else i)
            end = n if end < 0 else end
            output.append(path[i:end])
            i = end
    return "".join(output)


def resolve_iri(base: Optional[str], reference: str) -> str:
    """A relative reference resolved against a base IRI, by RFC 3986 section 5.2 (I66).

    Every scheme is resolved alike, so a `urn:`, `tag:` or `file:` base works as `http:` does
    (Python's urljoin leaves schemes it does not know unresolved). With no base, or an absolute
    reference, the reference is returned as it is."""
    if not base:
        return reference
    if _SCHEME.match(reference):
        return _join_parts(*_strict(reference))
    scheme, authority, path, query, fragment = _IRI_PARTS.match(base).groups()
    r_scheme, r_authority, r_path, r_query, r_fragment = _IRI_PARTS.match(reference).groups()
    if r_scheme is not None:
        # Text before a colon that is no scheme (`a_b:c`, a prefix nobody declared) is not cut
        # off: it is kept as the start of a relative path, as urljoin kept it.
        r_path = f"{r_scheme}:{r_path}" if r_authority is None else r_path
        if r_authority is not None:
            return reference
    if r_authority is not None:
        authority, path, query = r_authority, _remove_dot_segments(r_path), r_query
    elif r_path == "":
        query = r_query if r_query is not None else query
    else:
        if r_path.startswith("/"):
            path = _remove_dot_segments(r_path)
        else:
            if authority is not None and path == "":
                merged = "/" + r_path
            else:
                merged = path[:path.rfind("/") + 1] + r_path
            path = _remove_dot_segments(merged)
        query = r_query
    return _join_parts(scheme, authority, path, query, r_fragment)


def _strict(reference: str) -> Tuple[Optional[str], ...]:
    scheme, authority, path, query, fragment = _IRI_PARTS.match(reference).groups()
    return scheme, authority, _remove_dot_segments(path), query, fragment


def _join_parts(scheme: Optional[str], authority: Optional[str], path: str, query: Optional[str], fragment: Optional[str]) -> str:
    """RFC 3986 section 5.3."""
    text = f"{scheme}:" if scheme is not None else ""
    if authority is not None:
        text += "//" + authority
    text += path
    if query is not None:
        text += "?" + query
    if fragment is not None:
        text += "#" + fragment
    return text


def parse_jsonld(text: str) -> List[Triple]:
    if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        raise InterchangeError("Input is larger than 5 MB")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InterchangeError(f"Not JSON: {exc.msg} on line {exc.lineno}") from exc
    triples: List[Triple] = []
    counter = [0]

    def fresh() -> BNode:
        counter[0] += 1
        return BNode(f"j{counter[0]}")

    def expand(term: str, context: Dict[str, Any]) -> str:
        if term in context and isinstance(context[term], str):
            return expand(context[term], {k: v for k, v in context.items() if k != term})
        if term in context and isinstance(context[term], dict) and isinstance(context[term].get("@id"), str):
            return expand(context[term]["@id"], {k: v for k, v in context.items() if k != term})
        prefix, sep, local = term.partition(":")
        if sep and not local.startswith("//") and prefix in context and isinstance(context[prefix], str):
            return context[prefix] + local
        if "@vocab" in context and isinstance(context["@vocab"], str) and not sep:
            return context["@vocab"] + term
        return term

    def merged(context: Dict[str, Any], local: Any) -> Dict[str, Any]:
        result = dict(context)
        for item in local if isinstance(local, list) else [local]:
            if isinstance(item, dict):
                result.update(item)
            elif isinstance(item, str) and item.rstrip("/") in _KNOWN_CONTEXTS:
                # schema.org's context, which nearly every page's structured data names (I53),
                # is known here and never fetched: its terms are schema.org's vocabulary.
                result.update(_KNOWN_CONTEXTS[item.rstrip("/")])
            elif item is not None:
                raise InterchangeError("Remote JSON-LD contexts are not fetched; inline the context")
        return result

    def term_type(key: str, context: Dict[str, Any]) -> Optional[str]:
        entry = context.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("@type"), str):
            return entry["@type"]
        return None

    def value_of(item: Any, context: Dict[str, Any], key: str, depth: int) -> Optional[Term]:
        if depth > MAX_DEPTH:
            raise InterchangeError("Nesting is too deep")
        declared = term_type(key, context)
        if isinstance(item, dict):
            if "@value" in item:
                raw = item["@value"]
                datatype = item.get("@type")
                if datatype == "@json":
                    return _json_lit(raw)
                if "@language" in item:
                    return Literal(str(raw), RDF_LANG_STRING, str(item["@language"]).lower())
                if datatype:
                    return Literal(str(raw), expand(str(datatype), context))
                return _plain_literal(raw)
            if "@list" in item:
                values = [value_of(entry, context, key, depth + 1) for entry in item["@list"]]
                values = [value for value in values if value is not None]
                if not values:
                    return IRI(RDF_NIL)
                head = fresh()
                current = head
                for position, entry in enumerate(values):
                    triples.append((current, IRI(RDF_FIRST), entry))
                    if position == len(values) - 1:
                        triples.append((current, IRI(RDF_REST), IRI(RDF_NIL)))
                    else:
                        following = fresh()
                        triples.append((current, IRI(RDF_REST), following))
                        current = following
                return head
            if set(item) == {"@id"}:
                return _node_ref(str(item["@id"]), context)
            return node(item, context, depth + 1)
        if declared == "@id":
            return _node_ref(str(item), context)
        if declared == "@json":
            return _json_lit(item)
        if declared and declared != "@vocab":
            return Literal(str(item), expand(declared, context))
        return _plain_literal(item)

    def _plain_literal(raw: Any) -> Literal:
        if isinstance(raw, bool):
            return Literal("true" if raw else "false", XSD + "boolean")
        if isinstance(raw, int):
            return Literal(str(raw), XSD + "integer")
        if isinstance(raw, float):
            return Literal(repr(raw), XSD + "double")
        if raw is None:
            raise InterchangeError("null values have no RDF form")
        return Literal(str(raw))

    def _node_ref(value: str, context: Dict[str, Any]) -> Union[IRI, BNode]:
        if value.startswith("_:"):
            return BNode("u" + value[2:])
        # A node's id is a compact IRI, an absolute one, or relative to the document's @base
        # (I66); @vocab names properties and types, not nodes.
        prefix, sep, local = value.partition(":")
        if sep and not local.startswith("//") and prefix in context:
            # A prefix is a term that maps to an IRI, written out or as a term definition.
            target = context[prefix].get("@id") if isinstance(context[prefix], dict) else context[prefix]
            if isinstance(target, str):
                return IRI(target + local)
        base = context.get("@base")
        return IRI(resolve_iri(base, value) if isinstance(base, str) and base else value)

    def node(item: Dict[str, Any], context: Dict[str, Any], depth: int) -> Union[IRI, BNode]:
        if depth > MAX_DEPTH:
            raise InterchangeError("Nesting is too deep")
        context = merged(context, item.get("@context")) if "@context" in item else context
        # A term the context makes an alias of @id or @type, as schema.org's context does with
        # `id` and `type` (I53), stands for that keyword.
        item = {(context[key] if isinstance(context.get(key), str) and context[key] in ("@id", "@type") else key): value
                for key, value in item.items()}
        subject: Union[IRI, BNode] = _node_ref(str(item["@id"]), context) if "@id" in item else fresh()
        for key, values in item.items():
            if key in ("@id", "@context"):
                continue
            if key == "@graph":
                for child in values if isinstance(values, list) else [values]:
                    node(child, context, depth + 1)
                continue
            if key == "@type":
                for value in values if isinstance(values, list) else [values]:
                    triples.append((subject, IRI(RDF_TYPE), IRI(expand(str(value), context))))
                continue
            if key.startswith("@"):
                continue
            predicate = expand(key, context)
            if predicate == "@type":
                continue
            for value in values if isinstance(values, list) else [values]:
                obj = value_of(value, context, key, depth + 1)
                if obj is not None:
                    triples.append((subject, IRI(predicate), obj))
        return subject

    roots = document if isinstance(document, list) else [document]
    for root in roots:
        if not isinstance(root, dict):
            raise InterchangeError("JSON-LD must be an object or an array of objects")
        context = merged({}, root.get("@context")) if "@context" in root else {}
        if "@graph" in root and set(root) <= {"@graph", "@context", "@id"}:
            for child in root["@graph"] if isinstance(root["@graph"], list) else [root["@graph"]]:
                node(child, context, 1)
        else:
            node(root, context, 1)
    return triples


XML_NS = "{http://www.w3.org/XML/1998/namespace}"
_RDFXML_SYNTAX_ATTRS = {RDF + name for name in ("about", "ID", "nodeID", "resource", "datatype", "parseType", "aboutEach",
                                                 "aboutEachPrefix", "bagID")}
_RDFXML_NO_NODE = {RDF + name for name in ("RDF", "ID", "about", "parseType", "resource", "nodeID", "datatype", "li",
                                            "aboutEach", "aboutEachPrefix", "bagID")}


# Each part matches one way only (a comment's body cannot hold "-->", the subset's text cannot
# hold "]" outside quotes), so a document that does not match fails in linear time.
_COMMENT = r"<!--(?:[^-]|-(?!->))*-->"
_DOCTYPE = re.compile(r"\A(\ufeff?\s*(?:<\?xml[^>]*\?>)?\s*(?:" + _COMMENT + r"\s*)*)<!DOCTYPE\s+[\w:.-]+\s*\[((?:[^\]\"']|\"[^\"]*\"|'[^']*')*)\]\s*>")
_ENTITY = re.compile(r"<!ENTITY\s+([A-Za-z_][\w.-]*)\s+(?:\"([^\"]*)\"|'([^']*)')\s*>")
_XML_PREDEFINED = {"amp", "lt", "gt", "quot", "apos"}
MAX_ENTITIES = 1000
# The file itself is held to MAX_INPUT_BYTES; its namespace abbreviations may lengthen it to four
# times that, the size a set of files may reach (I63). FIBO's list of the world's markets, 4.75 MB
# as published, is about 6 MB expanded. Each value is plain text of 2,000 characters at most and
# refers to nothing, so the growth stays linear in the file.
MAX_EXPANDED_BYTES = 4 * 5 * 1024 * 1024


def _expand_prefix_entities(text: str) -> str:
    """Expand the entities of an RDF/XML document type that only abbreviate text (I49).

    Protégé and the EDM Council's FIBO write `<!DOCTYPE rdf:RDF [<!ENTITY owl "http://…#">]>` and
    then `&owl;Class` in attribute values. Only that shape is read: an internal subset made of
    nothing but comments and general entities whose values are plain text, with no `&`, `%`, `<`,
    `>` or quote, so no entity refers to another, nothing is fetched (no SYSTEM or PUBLIC) and
    no markup is added. The expanded document may not exceed the input limit. Anything else in
    the document type leaves it in place, and the caller refuses it as before.
    """
    match = _DOCTYPE.match(text)
    if not match:
        return text
    subset = match.group(2)
    rest = re.sub(_COMMENT, "", subset)
    entities: Dict[str, str] = {}
    for declaration in _ENTITY.finditer(rest):
        name, value = declaration.group(1), declaration.group(2) if declaration.group(2) is not None else declaration.group(3)
        if name in _XML_PREDEFINED or name in entities or re.search(r"[&%<>\"']", value) or len(value) > 2000:
            return text
        entities[name] = value
    if _ENTITY.sub("", rest).strip() or len(entities) > MAX_ENTITIES:
        return text  # a parameter entity, an external one or another declaration: refused
    body = text[match.end():]
    references = re.compile(r"&(" + "|".join(re.escape(name) for name in sorted(entities, key=len, reverse=True)) + r");") if entities else None
    if references is None:
        return match.group(1) + body
    # A CDATA section's text is literal, and a comment's is not read: neither is expanded, and a
    # CDATA marker inside a comment does not hide the references after it.
    parts = re.split(r"(" + _COMMENT + r"|<!\[CDATA\[(?:[^\]]|\](?!\]>))*\]\]>)", body)
    size = len(match.group(1).encode("utf-8"))
    for index in range(0, len(parts), 2):
        size += len(parts[index].encode("utf-8")) + sum(len(entities[found.group(1)].encode("utf-8")) - len(found.group(0))
                                                        for found in references.finditer(parts[index]))
    size += sum(len(parts[index].encode("utf-8")) for index in range(1, len(parts), 2))
    if size > MAX_EXPANDED_BYTES:
        raise InterchangeError(f"Input is larger than {MAX_EXPANDED_BYTES} bytes once its entities are expanded")
    budget = _EXPANSION_BUDGET.get()
    if budget is not None:
        # The files of one set share one allowance for growth, so 500 files cannot each grow
        # to the ceiling.
        budget[0] -= max(0, size - len(text.encode("utf-8")))
        if budget[0] < 0:
            raise InterchangeError(f"The files together grow by more than {MAX_EXPANDED_BYTES} bytes once their entities are expanded")
    for index in range(0, len(parts), 2):
        parts[index] = references.sub(lambda found: entities[found.group(1)], parts[index])
    return match.group(1) + "".join(parts)


def parse_rdfxml(text: str) -> List[Triple]:
    """Read RDF/XML (W3C RDF 1.1 XML Syntax), the one syntax OWL 2 requires a tool to read.

    Covers node elements (typed or `rdf:Description`), `rdf:about`, `rdf:ID`, `rdf:nodeID`,
    property attributes, `rdf:resource`, `rdf:datatype`, `xml:lang`, `xml:base`, `rdf:li`, and
    `rdf:parseType` "Resource", "Collection" and "Literal". It does not reify a statement whose
    property element carries `rdf:ID`; the statement itself is kept. Of a document type, only the
    namespace abbreviations Protégé and FIBO write are read (`_expand_prefix_entities`); any other
    declaration is refused rather than expanded, because the caller chooses the file.
    """
    import xml.etree.ElementTree as ElementTree

    if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        raise InterchangeError(f"Input is larger than {MAX_INPUT_BYTES} bytes")
    text = _expand_prefix_entities(text)
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise InterchangeError("RDF/XML with a DOCTYPE or entity declarations is not read")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise InterchangeError(f"Not well-formed XML: {exc}") from None
    triples: List[Triple] = []
    counter = [0]

    def name_of(tag: str) -> str:
        if not tag.startswith("{"):
            raise InterchangeError(f"Element or attribute '{tag}' has no namespace")
        namespace, local = tag[1:].split("}", 1)
        return namespace + local

    def attributes(element: Any) -> Dict[str, str]:
        # ElementTree spells a namespaced attribute `{namespace}local`; here it is the IRI.
        return {name_of(key): value for key, value in element.attrib.items()
                if key.startswith("{") and not key.startswith(XML_NS)}

    def fresh() -> BNode:
        counter[0] += 1
        return BNode(f"x{counter[0]}")

    def resolve(base: Optional[str], reference: str) -> IRI:
        return IRI(resolve_iri(base, reference) if base else reference)

    def scope(element: Any, base: Optional[str], lang: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        if XML_NS + "base" in element.attrib:
            base = resolve_iri(base, element.attrib[XML_NS + "base"]) if base else element.attrib[XML_NS + "base"]
        if XML_NS + "lang" in element.attrib:
            lang = element.attrib[XML_NS + "lang"].lower() or None
        return base, lang

    def plain(value: str, lang: Optional[str]) -> Literal:
        return Literal(value, RDF_LANG_STRING, lang) if lang else Literal(value)

    def property_attributes(element: Any, subject: Union[IRI, BNode], base: Optional[str], lang: Optional[str]) -> None:
        for predicate, value in attributes(element).items():
            if predicate in _RDFXML_SYNTAX_ATTRS:
                continue
            if predicate == RDF_TYPE:
                triples.append((subject, IRI(RDF_TYPE), resolve(base, value)))
            else:
                triples.append((subject, IRI(predicate), plain(value, lang)))

    def node_element(element: Any, base: Optional[str], lang: Optional[str], depth: int) -> Union[IRI, BNode]:
        if depth > MAX_DEPTH:
            raise InterchangeError(f"Nesting deeper than {MAX_DEPTH} levels")
        base, lang = scope(element, base, lang)
        tag = name_of(element.tag)
        if tag in _RDFXML_NO_NODE:
            raise InterchangeError(f"<{tag}> cannot describe a node")
        attrs = attributes(element)
        if RDF + "about" in attrs:
            subject: Union[IRI, BNode] = resolve(base, attrs[RDF + "about"])
        elif RDF + "ID" in attrs:
            subject = resolve(base, "#" + attrs[RDF + "ID"])
        elif RDF + "nodeID" in attrs:
            subject = BNode("n" + attrs[RDF + "nodeID"])
        else:
            subject = fresh()
        if tag != RDF + "Description":
            triples.append((subject, IRI(RDF_TYPE), IRI(tag)))
        property_attributes(element, subject, base, lang)
        property_elements(element, subject, base, lang, depth)
        return subject

    def property_elements(element: Any, subject: Union[IRI, BNode], base: Optional[str], lang: Optional[str], depth: int) -> None:
        item = 0
        for child in element:
            child_base, child_lang = scope(child, base, lang)
            predicate = name_of(child.tag)
            if predicate == RDF + "li":
                item += 1
                predicate = f"{RDF}_{item}"
            elif predicate in _RDFXML_NO_NODE or predicate == RDF + "Description":
                raise InterchangeError(f"<{predicate}> cannot be a property")
            attrs = attributes(child)
            parse_type = attrs.get(RDF + "parseType")
            nested = list(child)
            if parse_type == "Resource":
                obj: Term = fresh()
                triples.append((subject, IRI(predicate), obj))
                property_elements(child, obj, child_base, child_lang, depth + 1)
            elif parse_type == "Collection":
                items = [node_element(node, child_base, child_lang, depth + 1) for node in nested]
                head: Term = IRI(RDF_NIL)
                for node in reversed(items):
                    cell = fresh()
                    triples.append((cell, IRI(RDF_FIRST), node))
                    triples.append((cell, IRI(RDF_REST), head))
                    head = cell
                triples.append((subject, IRI(predicate), head))
            elif parse_type is not None:
                # "Literal" and any other value: the content, as XML, is the literal (7.2.17).
                content = (child.text or "") + "".join(ElementTree.tostring(node, encoding="unicode") for node in nested)
                triples.append((subject, IRI(predicate), Literal(content, RDF + "XMLLiteral")))
            elif nested:
                if len(nested) != 1:
                    raise InterchangeError(f"<{predicate}> holds more than one node")
                triples.append((subject, IRI(predicate), node_element(nested[0], child_base, child_lang, depth + 1)))
            elif RDF + "resource" in attrs or RDF + "nodeID" in attrs or any(key not in _RDFXML_SYNTAX_ATTRS for key in attrs):
                if RDF + "resource" in attrs:
                    obj = resolve(child_base, attrs[RDF + "resource"])
                elif RDF + "nodeID" in attrs:
                    obj = BNode("n" + attrs[RDF + "nodeID"])
                else:
                    obj = fresh()
                triples.append((subject, IRI(predicate), obj))
                property_attributes(child, obj, child_base, child_lang)
            elif RDF + "datatype" in attrs:
                triples.append((subject, IRI(predicate), Literal(child.text or "", resolve(child_base, attrs[RDF + "datatype"]).value)))
            else:
                triples.append((subject, IRI(predicate), plain(child.text or "", child_lang)))

    base, lang = scope(root, None, None)
    if name_of(root.tag) == RDF + "RDF":
        for element in root:
            node_element(element, base, lang, 1)
    else:
        node_element(root, base, lang, 1)
    return triples


def parse(text: str, fmt: str) -> List[Triple]:
    if fmt == "turtle":
        return parse_turtle(text)
    if fmt == "jsonld":
        return parse_jsonld(text)
    if fmt == "rdfxml":
        return parse_rdfxml(text)
    raise InterchangeError("format must be 'turtle', 'jsonld' or 'rdfxml'")


# ---------------------------------------------------------------------------
# Triples -> manifest
# ---------------------------------------------------------------------------


class _Graph:
    def __init__(self, triples: Iterable[Triple]):
        self.by_subject: Dict[Any, Dict[str, List[Term]]] = {}
        for subject, predicate, obj in triples:
            self.by_subject.setdefault(subject, {}).setdefault(predicate.value, []).append(obj)

    def values(self, subject: Any, predicate: str) -> List[Term]:
        return self.by_subject.get(subject, {}).get(predicate, [])

    def one(self, subject: Any, predicate: str) -> Optional[Term]:
        found = self.values(subject, predicate)
        return found[0] if found else None

    def types(self, subject: Any) -> set:
        return {value.value for value in self.values(subject, RDF_TYPE) if isinstance(value, IRI)}

    def subjects_of_type(self, *type_iris: str) -> List[Any]:
        wanted = set(type_iris)
        return [subject for subject in self.by_subject if self.types(subject) & wanted]

    def items(self, head: Term) -> List[Term]:
        out: List[Term] = []
        seen = set()
        # A list is usually a blank node, but may be named (QUDT names its unions, as
        # `qudt:TextTypeUnion`, and refers to them from many shapes) (I67).
        while (isinstance(head, BNode) or (isinstance(head, IRI) and head.value != RDF_NIL
                                           and self.one(head, RDF_FIRST) is not None)) and head not in seen:
            seen.add(head)
            first = self.one(head, RDF_FIRST)
            if first is not None:
                out.append(first)
            head = self.one(head, RDF_REST) or IRI(RDF_NIL)
        return out


def _text(term: Optional[Term]) -> Optional[str]:
    return term.lexical if isinstance(term, Literal) else None


def _label(graph: _Graph, subject: Any, predicate: str) -> Optional[str]:
    """Prefer an English or untagged literal, as a reader of a multilingual label would."""
    literals = [value for value in graph.values(subject, predicate) if isinstance(value, Literal)]
    for preferred in (lambda lit: lit.language in (None, "en"), lambda lit: (lit.language or "").startswith("en"), lambda lit: True):
        for literal in literals:
            if preferred(literal):
                return literal.lexical
    return None


def _is_true(term: Any) -> bool:
    """A boolean annotation, as xsd:boolean or as the plain text many ontologies write."""
    return isinstance(term, Literal) and term.lexical.strip().lower() in ("true", "1")


def _name_of(graph: "_Graph", subject: Any) -> Optional[str]:
    """rdfs:label, or skos:prefLabel where an ontology names its terms that way (I47)."""
    return _label(graph, subject, RDFS + "label") or _label(graph, subject, SKOS + "prefLabel")


def _description(graph: "_Graph", subject: Any) -> Optional[str]:
    """rdfs:comment, or the SKOS and Dublin Core terms many published ontologies use instead (I37)."""
    for predicate in (RDFS + "comment", SKOS + "definition", "http://purl.org/dc/terms/description",
                      "http://purl.org/dc/elements/1.1/description"):
        text = _label(graph, subject, predicate)
        if text:
            return text
    return None


def _number(term: Optional[Term]) -> Optional[Union[int, float]]:
    if not isinstance(term, Literal):
        return None
    try:
        value = float(term.lexical)
    except ValueError:
        return None
    return int(value) if value.is_integer() and re.fullmatch(r"[+-]?\d+", term.lexical.strip()) else value


def _literal_value(term: Term) -> Any:
    if isinstance(term, Literal):
        if term.datatype == RDF_JSON:
            return json.loads(term.lexical)
        if term.datatype == XSD + "boolean":
            return term.lexical == "true"
        if term.datatype.startswith(XSD) and _XSD_TO_BASE.get(term.datatype[len(XSD):]) in {"integer", "long", "short", "byte"}:
            try:
                return int(term.lexical)
            except ValueError:
                return term.lexical
        if term.datatype.startswith(XSD) and _XSD_TO_BASE.get(term.datatype[len(XSD):]) in {"double", "float", "decimal"}:
            number = _number(term)
            return number if number is not None else term.lexical
        return term.lexical
    if isinstance(term, IRI):
        return term.value
    return None


# OWL 2 datatype restrictions (I35): `xsd:integer[> 0]` is an owl:onDatatype with
# owl:withRestrictions, each restriction one XML Schema facet; an enumeration is owl:oneOf.
_FACETS = {"minInclusive": "minimum", "maxInclusive": "maximum", "minExclusive": "exclusive_minimum",
           "maxExclusive": "exclusive_maximum", "minLength": "min_length", "maxLength": "max_length", "pattern": "pattern"}


# schema.org's own data types (I51), under both of its namespaces. schema.org declares them as
# classes (`schema:Text a rdfs:Class, schema:DataType`), so they would otherwise become object types.
_SCHEMA_DATATYPES = {f"{base}{name}": XSD + xsd for base in ("http://schema.org/", "https://schema.org/") for name, xsd in {
    "Text": "string", "URL": "anyURI", "Number": "decimal", "Integer": "integer", "Float": "double", "Boolean": "boolean",
    "Date": "date", "DateTime": "dateTime", "Time": "time", "DataType": "string"}.items()}


def _schema_datatype(graph: "_Graph", iri: Any, depth: int = 0) -> Optional[str]:
    """The XSD datatype a schema.org data type, or a subclass of one, stands for (I51)."""
    if not isinstance(iri, IRI) or depth > 8:
        return None
    if iri.value in _SCHEMA_DATATYPES:
        return _SCHEMA_DATATYPES[iri.value]
    for parent in graph.values(iri, RDFS + "subClassOf"):
        found = _schema_datatype(graph, parent, depth + 1)
        if found:
            return found
    kinds = graph.types(iri)
    if any(kind in _SCHEMA_DATATYPES for kind in kinds) and (RDFS + "Class" in kinds or OWL + "Class" in kinds):
        return XSD + "string"  # a data type schema.org added later, such as CssSelectorType
    return None


def _data_range(graph: "_Graph", term: Optional[Term], depth: int = 0) -> Tuple[Optional[str], Dict[str, Any], List[str]]:
    """The XSD datatype a property's range comes down to, the rules the range states, and what
    it states that has no form here. A named datatype is followed to its definition."""
    if term is None or depth > 8:
        return None, {}, []
    if isinstance(term, IRI):
        if base_type_for(term.value):
            return term.value, {}, []
        schema_type = _schema_datatype(graph, term)
        if schema_type:
            return schema_type, {}, []
        definition = graph.one(term, OWL + "equivalentClass")
        if definition is not None and RDFS + "Datatype" in graph.types(term):
            return _data_range(graph, definition, depth + 1)
        return None, {}, []
    members = graph.one(term, OWL + "oneOf")
    if members is not None:
        literals = [item for item in graph.items(members) if isinstance(item, Literal)]
        if not literals:
            return None, {}, []
        datatypes = {literal.datatype or XSD + "string" for literal in literals}
        if len(datatypes) == 1 and base_type_for(next(iter(datatypes))):
            return next(iter(datatypes)), {"enum": [_literal_value(literal) for literal in literals]}, []
        return XSD + "string", {"enum": [literal.lexical for literal in literals]}, []
    on = graph.one(term, OWL + "onDatatype")
    if on is not None:
        datatype, rules, lost = _data_range(graph, on, depth + 1)
        rules = dict(rules)
        restrictions = graph.one(term, OWL + "withRestrictions")
        for item in graph.items(restrictions) if restrictions is not None else []:
            for predicate in sorted(graph.by_subject.get(item, {})):
                facet = predicate[len(XSD):] if predicate.startswith(XSD) else predicate
                value = graph.one(item, predicate)
                if facet == "pattern" and isinstance(value, Literal):
                    rules["pattern"] = value.lexical
                elif facet == "length" and _number(value) is not None:
                    rules["min_length"] = rules["max_length"] = int(_number(value))
                elif facet in _FACETS and _number(value) is not None:
                    number = _number(value)
                    rules[_FACETS[facet]] = int(number) if facet in ("minLength", "maxLength") else number
                else:
                    lost.append(f"the facet {facet}")
        return datatype, rules, lost
    for word in ("unionOf", "intersectionOf", "datatypeComplementOf"):
        if graph.one(term, OWL + word) is not None:
            return None, {}, [f"an owl:{word} datatype"]
    return None, {}, []


def local_name(iri: str) -> str:
    for separator in ("#", "/", ":"):
        if separator in iri:
            tail = iri.rsplit(separator, 1)[1]
            if tail:
                return tail
    return iri


def _api_name(raw: str, taken: set, fallback: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "_", raw).strip("_") or fallback
    if not name[0].isalpha():
        name = f"{fallback}_{name}"
    candidate = name[:100]
    suffix = 2
    while candidate in taken:
        candidate = f"{name[:96]}_{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


@dataclass
class ImportResult:
    manifest: Dict[str, Any]
    report: Dict[str, Any]
    # The SKOS concept schemes read as object types (I34): type id -> (scheme, its concepts).
    skos: Optional[Dict[str, Tuple[IRI, List[IRI]]]] = None
    # Each imported class's IRI and the object type id it became (I64), so records name their
    # classes as the model does even where two classes share a local name.
    class_ids: Optional[Dict[str, str]] = None


TITLE_CANDIDATES = ("name", "title", "label", "displayName", "display_name", "prefLabel", "fullName", "full_name")


def choose_title_key(properties: Dict[str, Any], primary_key: Optional[str]) -> Tuple[Optional[str], bool]:
    """The property lists and links show for an object: a name-like string property, else the
    key. Returns (property, guessed), guessed being False when it is the key."""
    for candidate in TITLE_CANDIDATES:
        spec = properties.get(candidate)
        if isinstance(spec, dict) and property_base_type(spec) == "string":
            return candidate, True
    if primary_key and isinstance(properties.get(primary_key), dict):
        return primary_key, False
    return None, False


_CARDINALITY_PREDICATES = {
    # predicate: (sets sh:minCount, sets sh:maxCount)
    "cardinality": (True, True), "qualifiedCardinality": (True, True),
    "minCardinality": (True, False), "minQualifiedCardinality": (True, False),
    "maxCardinality": (False, True), "maxQualifiedCardinality": (False, True),
}


def _restrictions_as_shapes(triples: List[Triple]) -> Tuple[List[Triple], List[Dict[str, str]]]:
    """OWL restrictions on a class, read as the SHACL property shapes they correspond to (I29).

    Protégé and most hand-written OWL say "every equity has exactly one ticker" as
    `:Equity rdfs:subClassOf [ a owl:Restriction ; owl:onProperty :ticker ; owl:cardinality 1 ]`,
    not with SHACL. The restrictions a class places on one property become one property shape
    on that class: `owl:onProperty` the path; a minimum cardinality of one or more, or
    `owl:someValuesFrom`, `sh:minCount`; a maximum `sh:maxCount`; and a datatype or class from
    `owl:someValuesFrom`, `owl:allValuesFrom`, `owl:onDataRange` or `owl:onClass` (else the
    object property's `rdfs:range`) its `sh:datatype` or `sh:class`. So a restriction makes a
    property required, or a link many-to-one, exactly as the equivalent shape would. This is
    the closed-world reading SHACL makes of the same words; OWL's own open-world semantics would
    infer instead of refuse. Restrictions of another kind (`owl:hasValue`, an inverse or a
    property chain) are reported."""
    graph = _Graph(triples)
    notes: List[Dict[str, str]] = []
    gathered: Dict[Tuple[IRI, IRI], Dict[str, Any]] = {}
    extra: List[Triple] = []
    inverse_links: set = set()
    read = 0
    for subject, predicates in list(graph.by_subject.items()):
        if not isinstance(subject, IRI) or OP + "item" in predicates:
            # A class this platform wrote is taken whole from its `op:item`.
            continue
        # A defined class, `C owl:equivalentClass [ owl:intersectionOf ( N R ... ) ]`, is a
        # subclass of each member: its named classes become superclasses (so their properties
        # are inherited) and its restrictions apply as if stated with rdfs:subClassOf.
        superclasses: List[Term] = list(predicates.get(RDFS + "subClassOf", []))
        for equivalent in predicates.get(OWL + "equivalentClass", []):
            members = graph.items(graph.one(equivalent, OWL + "intersectionOf")) if isinstance(equivalent, BNode) else []
            if isinstance(equivalent, BNode) and OWL + "Restriction" in graph.types(equivalent):
                members = [equivalent]
            for member in members:
                superclasses.append(member)
                if isinstance(member, IRI) and member != subject:
                    extra.append((subject, IRI(RDFS + "subClassOf"), member))
        for restriction in superclasses:
            if not isinstance(restriction, BNode) or OWL + "Restriction" not in graph.types(restriction):
                continue
            on_property = graph.one(restriction, OWL + "onProperty")
            inverse = graph.one(on_property, OWL + "inverseOf") if isinstance(on_property, BNode) else None
            filler = next((value for predicate in ("someValuesFrom", "allValuesFrom", "onClass")
                           if isinstance(value := graph.one(restriction, OWL + predicate), IRI)), None)
            if isinstance(inverse, IRI) and filler is not None and OWL + "DatatypeProperty" not in graph.types(inverse) \
                    and graph.types(filler) & {OWL + "Class", RDFS + "Class"}:
                # `C ⊑ ∃ inverse(P).F`: some F has P to each C (I56). The link F to C is what this
                # says that a link can hold; how many there are has no form on F, so none is set.
                inverse_links.add((filler, inverse, subject))
                read += 1
                continue
            if not isinstance(on_property, IRI):
                notes.append({"code": "RESTRICTION_NOT_CARRIED", "subject": subject.value,
                              "message": "an owl:Restriction on an inverse or anonymous property has no property here"})
                continue
            if graph.one(restriction, OWL + "hasValue") is not None:
                notes.append({"code": "RESTRICTION_NOT_CARRIED", "subject": subject.value,
                              "message": f"owl:hasValue on {on_property.value} fixes a value, which has no form here"})
                continue
            read += 1
            entry = gathered.setdefault((subject, on_property), {"min": None, "max": None, "filler": None})
            for predicate, (sets_min, sets_max) in _CARDINALITY_PREDICATES.items():
                value = _number(graph.one(restriction, OWL + predicate))
                if isinstance(value, (int, float)):
                    if sets_min and value >= 1:
                        entry["min"] = max(entry["min"] or 0, int(value))
                    if sets_max:
                        entry["max"] = int(value) if entry["max"] is None else min(entry["max"], int(value))
            for predicate in ("someValuesFrom", "allValuesFrom", "onDataRange", "onClass"):
                value = graph.one(restriction, OWL + predicate)
                if isinstance(value, IRI):
                    entry["filler"] = entry["filler"] or value
                    if predicate == "someValuesFrom":
                        entry["min"] = max(entry["min"] or 0, 1)
                    break
    for counter, ((subject, on_property), entry) in enumerate(sorted(gathered.items(), key=lambda item: (item[0][0].value, item[0][1].value)), 1):
        if entry["max"] == 0:
            notes.append({"code": "RESTRICTION_NOT_CARRIED", "subject": subject.value,
                          "message": f"a maximum cardinality of 0 forbids {on_property.value} on this class, which has no form here"})
            continue
        filler = entry["filler"]
        if filler is None and OWL + "ObjectProperty" in graph.types(on_property):
            ranged = graph.one(on_property, RDFS + "range")
            filler = ranged if isinstance(ranged, IRI) else None
            if filler is None:
                notes.append({"code": "RESTRICTION_NOT_CARRIED", "subject": subject.value,
                              "message": f"a restriction on the object property {on_property.value} names no class, and the property has no range"})
                continue
        shape, path = BNode(f"restriction_shape_{counter}"), BNode(f"restriction_{counter}")
        extra.append((shape, IRI(RDF_TYPE), IRI(SH + "NodeShape")))
        extra.append((shape, IRI(SH + "targetClass"), subject))
        extra.append((shape, IRI(SH + "property"), path))
        extra.append((path, IRI(SH + "path"), on_property))
        if entry["min"]:
            extra.append((path, IRI(SH + "minCount"), Literal(str(entry["min"]), XSD + "integer")))
        if entry["max"] is not None:
            extra.append((path, IRI(SH + "maxCount"), Literal(str(entry["max"]), XSD + "integer")))
        if filler is not None:
            is_datatype = (filler.value.startswith(XSD) or filler.value in (RDFS + "Literal", RDF_LANG_STRING)
                           or RDFS + "Datatype" in graph.types(filler))
            extra.append((path, IRI(SH + ("datatype" if is_datatype else "class")), filler))
    for counter, (source, on_property, target) in enumerate(sorted(inverse_links, key=lambda item: tuple(term.value for term in item)), 1):
        if (source, on_property) in gathered:
            continue  # the source class already restricts the property itself
        shape, path = BNode(f"inverse_restriction_shape_{counter}"), BNode(f"inverse_restriction_{counter}")
        extra.extend([(shape, IRI(RDF_TYPE), IRI(SH + "NodeShape")), (shape, IRI(SH + "targetClass"), source),
                      (shape, IRI(SH + "property"), path), (path, IRI(SH + "path"), on_property), (path, IRI(SH + "class"), target)])
    if read:
        notes.append({"code": "RESTRICTIONS_READ_AS_SHAPES", "subject": "",
                      "message": f"{read} owl:Restriction(s) were read as the SHACL property shapes they correspond to"})
    return extra, notes


def triples_to_manifest(triples: List[Triple], *, package_id: str) -> ImportResult:
    """Read OWL classes and properties and SHACL shapes into a package manifest.

    A file this platform exported carries each item's manifest entry as an
    `op:item` annotation, and those are used as they are. Everything else is read
    from the standard terms; whatever has no place in a manifest is listed in the
    report rather than dropped silently.
    """
    restriction_triples, restriction_notes = _restrictions_as_shapes(triples)
    graph = _Graph(list(triples) + restriction_triples)
    notes: List[Dict[str, str]] = list(restriction_notes)

    def note(code: str, subject: Any, message: str) -> None:
        notes.append({"code": code, "subject": subject.value if isinstance(subject, IRI) else str(subject), "message": message})

    manifest: Dict[str, Any] = {"schema_version": 1, "package_id": package_id, "object_types": [], "link_types": [], "action_types": [], "dependencies": []}

    # -- items this platform wrote: taken whole, in their recorded order.
    own: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {"object_types": [], "link_types": [], "action_types": []}
    own_subjects: set = set()
    compact_ids: set = set()
    for subject, predicates in graph.by_subject.items():
        item = predicates.get(OP + "item")
        if not item or not isinstance(item[0], Literal) or item[0].datatype != RDF_JSON:
            continue
        types = graph.types(subject)
        bucket = ("object_types" if OWL + "Class" in types else
                  "link_types" if OWL + "ObjectProperty" in types else
                  "action_types" if OP + "ActionType" in types else None)
        if bucket is None:
            continue
        position = _number(graph.one(subject, OP + "position"))
        stored_item = json.loads(item[0].lexical)
        own[bucket].append((int(position) if isinstance(position, (int, float)) else 1 << 30, stored_item))
        own_subjects.add(subject)
        if bucket == "object_types" and _literal_value(graph.one(subject, OP + "inheritsProperties") or Literal("false", XSD + "boolean")) is True:
            compact_ids.add(str(stored_item.get("id", "")))
    for subject in graph.subjects_of_type(OWL + "Ontology"):
        extra = graph.one(subject, OP + "manifest")
        if isinstance(extra, Literal) and extra.datatype == RDF_JSON:
            stored = json.loads(extra.lexical)
            if isinstance(stored, dict):
                for key, value in stored.items():
                    if key not in ("object_types", "link_types", "action_types"):
                        manifest[key] = value
        manifest["package_id"] = package_id
    for bucket, entries in own.items():
        manifest[bucket] = [entry for _, entry in sorted(entries, key=lambda pair: pair[0])]
    if compact_ids:
        inherit_properties(manifest["object_types"], compact_ids)

    # -- everything described only in standard terms.
    class_iris = [subject for subject in graph.subjects_of_type(OWL + "Class", RDFS + "Class")
                  if isinstance(subject, IRI) and subject not in own_subjects and not subject.value.startswith((OWL, RDFS, RDF, XSD, SH))
                  and not _schema_datatype(graph, subject)]
    listed = set(class_iris)
    for shape in graph.subjects_of_type(SH + "NodeShape"):
        for target in graph.values(shape, SH + "targetClass"):
            if isinstance(target, IRI) and target not in listed and target not in own_subjects:
                class_iris.append(target)
                listed.add(target)
    class_iris = sorted(set(class_iris), key=lambda term: term.value)
    taken = {str(item.get("id")) for item in manifest["object_types"]}
    class_ids: Dict[IRI, str] = {}
    # Each class this platform wrote, by the id its `op:item` gives it, read once.
    own_class_by_id: Dict[str, List[IRI]] = {}
    for subject in own_subjects:
        if isinstance(subject, IRI) and OWL + "Class" in graph.types(subject):
            stored = graph.one(subject, OP + "item")
            if isinstance(stored, Literal):
                own_class_by_id.setdefault(str(json.loads(stored.lexical).get("id")), []).append(subject)
    for item in manifest["object_types"]:
        for subject in own_class_by_id.get(str(item.get("id")), []):
            class_ids[subject] = str(item.get("id"))
    new_types: Dict[IRI, Dict[str, Any]] = {}
    for iri in class_iris:
        type_id = _api_name(local_name(iri.value), taken, "Type")
        class_ids[iri] = type_id
        entry: Dict[str, Any] = {"id": type_id, "display_name": _name_of(graph, iri) or local_name(iri.value),
                                 "description": _description(graph, iri), "properties": {}, "primary_key": None}
        primary_key = _text(graph.one(iri, OP + "primaryKey"))
        if primary_key:
            entry["primary_key"] = primary_key
        if _is_true(graph.one(iri, OWL + "deprecated")) or OWL + "DeprecatedClass" in graph.types(iri):
            note("DEPRECATED_CLASS", iri, "The class is marked deprecated; an object type here has no such status, so it was imported as any other")
        new_types[iri] = entry

    def dependency_type(iri: Any) -> Optional[str]:
        """`<package_id>:<version>:<type_id>` for another platform package's type IRI, else None."""
        if not isinstance(iri, IRI):
            return None
        match = re.match(r"^urn:ontology-platform:package:([^:]+):([^:]+):([A-Za-z][A-Za-z0-9_]*)$", iri.value)
        if not match or match.group(1) == package_id:
            return None
        return f"{match.group(1)}:{match.group(2)}:{match.group(3)}"

    def end_id(term: Any) -> str:
        if term in new_types:
            return class_ids[term]
        package, version, type_id = str(dependency_type(term)).split(":")
        dependency = {"package_id": package, "version": version}
        if dependency not in manifest["dependencies"]:
            manifest["dependencies"].append(dependency)
        return f"{package}:{type_id}"

    includes_read: set = set()

    def inherited(prop: Any, predicate: str) -> List[Term]:
        """A property's own rdfs:domain or rdfs:range, or, where it states none, the nearest
        super-property's (I46): in RDFS a sub-property's statements entail its super's, so the
        super's domain and range hold for it too."""
        seen, frontier = {prop}, [prop]
        loose = _INCLUDES.get(predicate, ())
        while frontier:
            found = [value for term in frontier for value in graph.values(term, predicate)]
            if not found:
                # schema.org's domainIncludes and rangeIncludes, which SOSA, DCAT's profiles and
                # schema.org itself use in place of rdfs:domain and rdfs:range (I48): each class
                # named may carry the property, so it is read as a union, as owl:unionOf is.
                found = [value for term in frontier for name in loose for value in graph.values(term, name)]
                if found:
                    includes_read.add(prop)
            if found:
                return found
            frontier = [parent for term in frontier for parent in graph.values(term, RDFS + "subPropertyOf")
                        if isinstance(parent, IRI) and parent not in seen]
            seen.update(frontier)
        return []

    def domains(prop: Any) -> List[IRI]:
        found: List[IRI] = []
        for domain in inherited(prop, RDFS + "domain"):
            if isinstance(domain, IRI):
                found.append(domain)
            elif isinstance(domain, BNode):
                members = graph.one(domain, OWL + "unionOf")
                if members is not None:
                    found.extend(item for item in graph.items(members) if isinstance(item, IRI))
        return found

    # Datatype properties: a property whose range is a datatype, or that OWL says is one.
    property_specs: Dict[Tuple[IRI, str], Dict[str, Any]] = {}
    names_by_owner: Dict[Any, set] = {}
    property_names: Dict[Tuple[IRI, IRI], str] = {}
    datatype_props = [subject for subject in graph.by_subject if isinstance(subject, IRI) and subject not in own_subjects and (
        OWL + "DatatypeProperty" in graph.types(subject)
        or (any(_data_range(graph, rng)[0] for rng in inherited(subject, RDFS + "range"))
            # schema.org's `rangeIncludes Text, Person` may hold either: the link to the class is kept (I51).
            and not (subject in includes_read and any(isinstance(rng, IRI) and rng in new_types for rng in inherited(subject, RDFS + "range"))))
    )]
    for prop in sorted(datatype_props, key=lambda term: term.value):
        targets = [domain for domain in domains(prop) if domain in new_types]
        if not targets and domains(prop) and all(domain in own_subjects for domain in domains(prop)):
            continue  # a property of an object type this platform wrote; its op:item carries it
        if not targets:
            note("NO_DOMAIN", prop, "Datatype property has no rdfs:domain among the imported classes, so no object type receives it")
            continue
        if len(graph.values(prop, RDFS + "domain")) > 1:
            note("MULTIPLE_DOMAINS", prop, "OWL reads several domains as their intersection; the property was added to each class instead")
        ranges = inherited(prop, RDFS + "range")
        range_term = next((rng for rng in ranges if isinstance(rng, IRI)), None) or next(iter(ranges), None)
        datatype, range_rules, not_carried = _data_range(graph, range_term)
        for other in ranges:
            # OWL reads several ranges as their intersection: a plain datatype and a restricted
            # one together mean the restricted one (I39).
            if other is not range_term:
                other_type, other_rules, other_lost = _data_range(graph, other)
                if prop in includes_read and datatype and other_type and other_type != datatype:
                    datatype = XSD + "string"  # rangeIncludes is a union: text holds either (I51)
                datatype = datatype or other_type
                range_rules = {**range_rules, **other_rules}
                not_carried = not_carried + other_lost
        for item in not_carried:
            note("CONSTRAINT_NOT_CARRIED", prop, f"The range states {item}, which has no form here; not imported")
        range_iri = datatype or (range_term.value if isinstance(range_term, IRI) else XSD + "string")
        stated = _text(graph.one(prop, OP + "baseType"))
        base_type = stated or base_type_for(range_iri)
        if base_type is None:
            note("UNKNOWN_DATATYPE", prop, f"Range {range_iri} has no base type here; read as string")
            base_type = "string"
        for target in targets:
            names = names_by_owner.setdefault(target, set())
            name = _api_name(_property_local(prop.value, class_ids.get(target, "")), names, "property")
            property_names[(target, prop)] = name
            spec: Dict[str, Any] = {"type": _runtime_type(base_type), "base_type": base_type, "required": False}
            label = _name_of(graph, prop)
            if label and label != name:
                spec["display_name"] = label
            comment = _description(graph, prop)
            if comment:
                spec["description"] = comment
            spec.update(json.loads(json.dumps(range_rules)))
            if OWL + "InverseFunctionalProperty" in graph.types(prop):
                spec["unique"] = True  # I38
            if _is_true(graph.one(prop, OWL + "deprecated")) or OWL + "DeprecatedProperty" in graph.types(prop):
                spec["status"] = "archived"  # I45: kept for old data, enforced on nothing
            property_specs[(target, name)] = spec

    # Object properties become link types between two imported classes.
    links: List[Dict[str, Any]] = []
    datatype_set = set(datatype_props)
    link_ids = {str(item.get("id")) for item in manifest["link_types"]}
    object_props = [subject for subject in graph.by_subject if isinstance(subject, IRI) and subject not in own_subjects and (
        OWL + "ObjectProperty" in graph.types(subject)
        or any(isinstance(rng, IRI) and rng in new_types for rng in inherited(subject, RDFS + "range"))
    ) and subject not in datatype_set]
    inverse_seen: set = set()
    link_by_prop: Dict[IRI, Dict[str, Any]] = {}
    # Who declares itself the inverse of each property, read once rather than for every property.
    declared_inverse_of: Dict[Any, List[Any]] = {}
    for subject, predicates in graph.by_subject.items():
        for named in predicates.get(OWL + "inverseOf", []):
            declared_inverse_of.setdefault(named, []).append(subject)
    for prop in sorted(object_props, key=lambda term: term.value):
        if prop in inverse_seen:
            note("INVERSE_MERGED", prop, "Declared as the inverse of a link already imported; one link type covers both directions")
            continue
        for inverse in graph.values(prop, OWL + "inverseOf"):
            inverse_seen.add(inverse)
        inverse_seen.update(declared_inverse_of.get(prop, []))
        # An end may be another platform package's type, named by that version's IRI: it
        # becomes `<package_id>:<type_id>` and the package a dependency (I22).
        sources = [domain for domain in domains(prop) if domain in new_types or dependency_type(domain)]
        targets = [rng for rng in inherited(prop, RDFS + "range") if isinstance(rng, IRI)
                   and (rng in new_types or dependency_type(rng))]
        if not any(end in new_types for end in sources + targets):
            sources, targets = [], []
        if (not sources or not targets) and any(domain in own_subjects for domain in domains(prop)):
            continue
        if not sources or not targets:
            note("NO_ENDPOINTS", prop, "Object property needs an rdfs:domain and rdfs:range among the imported classes to become a link type")
            continue
        if any(_data_range(graph, rng)[0] for rng in inherited(prop, RDFS + "range")):
            note("DATA_RANGE_DROPPED", prop, "The range also allows a plain value, such as text; the link to the class was kept and the plain value is not")
        types = graph.types(prop)
        functional = OWL + "FunctionalProperty" in types
        inverse_functional = OWL + "InverseFunctionalProperty" in types
        cardinality = ("ONE_TO_ONE" if functional and inverse_functional else "MANY_TO_ONE" if functional
                       else "ONE_TO_MANY" if inverse_functional else "MANY_TO_MANY")
        for source in sources:
            for target in targets:
                source_id, target_id = end_id(source), end_id(target)
                link_id = _api_name(local_name(prop.value) if len(sources) * len(targets) == 1 else f"{local_name(prop.value)}_{local_name(source_id)}_{local_name(target_id)}", link_ids, "link")
                link = {"id": link_id, "display_name": _name_of(graph, prop) or local_name(prop.value),
                        "description": _description(graph, prop),
                        "source_object_type_id": source_id, "target_object_type_id": target_id,
                        "cardinality": cardinality}
                links.append(link)
                link_by_prop.setdefault(prop, link)
                link_by_prop[(prop, source_id, target_id)] = link  # type: ignore[index]

    for prop in sorted(includes_read, key=lambda term: term.value):
        note("INCLUDES_READ", prop, "schema:domainIncludes or rangeIncludes was read as the property's classes, each of which may carry it")

    # SHACL shapes add the value rules, and may declare properties OWL did not.
    pair_rules: List[Tuple[IRI, IRI, str, IRI]] = []
    for shape in sorted(graph.subjects_of_type(SH + "NodeShape"), key=lambda term: str(getattr(term, "value", term))):
        if shape in own_subjects:
            continue
        targets = [target for target in graph.values(shape, SH + "targetClass") if isinstance(target, IRI)]
        if isinstance(shape, IRI) and shape in new_types:
            targets.append(shape)
        # A shape that is also the class it targets (`q:Unit a sh:NodeShape ; sh:targetClass
        # q:Unit`, as QUDT writes) is read once, not twice.
        for target in dict.fromkeys(targets):
            if target not in new_types:
                continue
            for property_shape in graph.values(shape, SH + "property"):
                _apply_property_shape(graph, target, property_shape, new_types, class_ids, property_specs,
                                      property_names, links, link_ids, link_by_prop, note, names_by_owner, pair_rules)

    _settle_fixed_values(property_specs, note)
    # A property the OWL reading left without ends may have one from a shape or a restriction;
    # it is then not reported as having none.
    shaped = {key[0].value for key in link_by_prop if isinstance(key, tuple)}
    notes[:] = [item for item in notes if not (item["code"] == "NO_ENDPOINTS" and item["subject"] in shaped)]

    # Subclasses inherit their superclasses' properties (RDFS: a domain applies to every subclass).
    parents: Dict[IRI, List[IRI]] = {iri: [parent for parent in graph.values(iri, RDFS + "subClassOf") if isinstance(parent, IRI) and parent in new_types]
                                     for iri in new_types}
    for iri, named in parents.items():
        if named:
            # The hierarchy, kept so that the export can state each property once, on the class
            # that declares it (I52). The type's own properties stay the full, inherited list.
            new_types[iri]["parents"] = list(dict.fromkeys(new_types[parent]["id"] for parent in named if parent != iri))

    cycles_noted: set = set()

    def ancestors(iri: IRI) -> List[IRI]:
        seen: List[IRI] = []
        visited: set = set()
        stack = list(parents.get(iri, []))
        while stack:
            parent = stack.pop()
            if parent == iri:
                if iri not in cycles_noted:
                    cycles_noted.add(iri)
                    note("HIERARCHY_CYCLE", iri, "Class is its own ancestor through rdfs:subClassOf")
                continue
            if parent in visited:
                continue
            visited.add(parent)
            seen.append(parent)
            stack.extend(parents.get(parent, []))
        return seen

    names_of: Dict[Any, List[Tuple[Any, str]]] = {}
    for (owner, named), name in property_names.items():
        names_of.setdefault(named, []).append((owner, name))
    # SHACL's way of saying a property's values are unique (I38): a shape whose focus nodes are
    # the property's values (sh:targetObjectsOf) allows each at most one subject on the inverse path.
    for shape in graph.subjects_of_type(SH + "NodeShape"):
        if shape in own_subjects:
            continue
        for prop in graph.values(shape, SH + "targetObjectsOf"):
            for property_shape in graph.values(shape, SH + "property"):
                path = graph.one(property_shape, SH + "path")
                if path is None or isinstance(path, IRI) or graph.one(path, SH + "inversePath") != prop \
                        or _number(graph.one(property_shape, SH + "maxCount")) != 1:
                    continue
                for owner, name in names_of.get(prop, []):
                    if (owner, name) in property_specs:
                        property_specs[(owner, name)]["unique"] = True

    # Pair rules name another property by IRI; with every property named, they take its name (I33).
    for target, path, key, other in pair_rules:
        name = property_names.get((target, path))
        other_name = next((property_names[(owner, other)] for owner in [target, *ancestors(target)]
                           if (owner, other) in property_names), None)
        if name is None or other_name is None or other_name == name or (target, name) not in property_specs:
            note("CONSTRAINT_NOT_CARRIED", path, f"sh:{_PAIR_PREDICATES[key]} names {other.value}, which the class does not have; not imported")
            continue
        property_specs[(target, name)][key] = other_name

    # Each class's own property specs, in the order they were declared, indexed once: walking
    # every spec for every ancestor of every class grew with the square of a large model.
    specs_by_owner: Dict[Any, List[Tuple[str, Dict[str, Any]]]] = {}
    for (owner, name), spec in property_specs.items():
        specs_by_owner.setdefault(owner, []).append((name, spec))
    for iri, entry in new_types.items():
        own_props = dict(specs_by_owner.get(iri, []))
        inherited: Dict[str, Any] = {}
        for parent in ancestors(iri):
            for name, spec in specs_by_owner.get(parent, []):
                if name not in own_props and name not in inherited:
                    inherited[name] = dict(spec)
        entry["properties"] = {**inherited, **own_props}
        if entry.get("primary_key") and entry["primary_key"] not in entry["properties"]:
            note("PRIMARY_KEY_UNDECLARED", iri, "op:primaryKey names a property the class does not have; dropped")
            entry["primary_key"] = None
        if not entry.get("primary_key"):
            # OWL 2 states a key as owl:hasKey (I36); this platform keys a type by one property.
            # A key stated on a superclass holds for its subclasses' individuals too.
            keyed = next((owner for owner in [iri, *ancestors(iri)] if graph.values(owner, OWL + "hasKey")), iri)
            for keys in graph.values(keyed, OWL + "hasKey")[:1]:
                members = graph.items(keys)
                named = [next((property_names[(owner, member)] for owner in [iri, *ancestors(iri)]
                               if (owner, member) in property_names), None) for member in members]
                if len(members) == 1 and named[0] in entry["properties"]:
                    entry["primary_key"] = named[0]
                elif len(members) > 1:
                    note("COMPOUND_KEY", iri, f"owl:hasKey names {len(members)} properties; a type here is keyed by one, so it was not used")
                else:
                    note("PRIMARY_KEY_UNDECLARED", iri, "owl:hasKey names a property the class does not have; not used")
        if not entry.get("primary_key"):
            # OWL names an individual by its IRI, which no property holds. The records that
            # triples_to_records writes carry it as `id`, the IRI's local name, so a class
            # with no declared key gets that property as its key: an installed type then
            # has a key, and a record's `id` lands in it.
            if "id" in entry["properties"]:
                # The ontology's own `id` that is not the class's key (QUDT's qudt:id) is `id_2`,
                # the name the records reader has always given its values, so the key below is
                # free for the individual's local name and those values still load (I62).
                renamed = _api_name("id", set(entry["properties"]), "property")
                entry["properties"] = {(renamed if name == "id" else name): spec for name, spec in entry["properties"].items()}
                for spec in entry["properties"].values():
                    for rule in ("less_than", "less_than_or_equals", "equals", "disjoint"):
                        if isinstance(spec, dict) and spec.get(rule) == "id":
                            spec[rule] = renamed
                if entry.get("title_key") == "id":
                    entry["title_key"] = renamed
                note("PROPERTY_RENAMED", iri, f"The class's own property `id` is not its key; it is `{renamed}`, and `id` holds the individual's local name")
            entry["properties"]["id"] = {"type": "string", "base_type": "string", "required": True}
            entry["primary_key"] = "id"
            note("KEY_ADDED", iri, "No key was declared; added property `id` (the individual's local name) as the primary key")
        if not entry.get("title_key"):
            title_key, guessed = choose_title_key(entry["properties"], entry.get("primary_key"))
            if title_key:
                entry["title_key"] = title_key
                if guessed:
                    note("TITLE_KEY_GUESSED", iri, f"`{title_key}` was taken as the property lists show for an object")

    manifest["object_types"].extend(new_types[iri] for iri in class_iris)
    manifest["link_types"].extend(links)

    # An ontology read in the same set of files (I50), by its IRI or its version IRI.
    imports_noted: set = set()
    read_here = {iri.value.rstrip("/#") for subject in graph.subjects_of_type(OWL + "Ontology") if isinstance(subject, IRI)
                 for iri in [subject, *graph.values(subject, OWL + "versionIRI")] if isinstance(iri, IRI)}
    for subject in graph.subjects_of_type(OWL + "Ontology"):
        for imported in graph.values(subject, OWL + "imports"):
            if isinstance(imported, IRI) and imported.value.rstrip("/#") in read_here:
                continue
            if imported in imports_noted:
                continue  # several modules import the same ontology: one note
            imports_noted.add(imported)
            if isinstance(imported, IRI):
                match = re.match(r"^urn:ontology-platform:package:([^:]+):([^:]+)$", imported.value)
                if match:
                    dependency = {"package_id": match.group(1), "version": match.group(2)}
                    if dependency not in manifest["dependencies"]:
                        manifest["dependencies"].append(dependency)
                else:
                    note("IMPORT_NOT_FOLLOWED", imported, "owl:imports of an ontology outside this platform is not fetched; import its file in the same set (I50), or as its own package")
        # The ontology's licence (I44), which the pitfall scan asks every package for, as Dublin
        # Core or Creative Commons write it. A manifest this platform wrote keeps its own.
        if not manifest.get("license"):
            for predicate in (DCT + "license", DCT + "rights", "http://purl.org/dc/elements/1.1/rights",
                              "http://creativecommons.org/ns#license", "https://schema.org/license", "http://schema.org/license"):
                stated = graph.one(subject, predicate)
                if isinstance(stated, IRI):
                    manifest["license"] = stated.value
                elif isinstance(stated, Literal) and stated.lexical.strip():
                    manifest["license"] = stated.lexical.strip()
                if manifest.get("license"):
                    break

    skos = _skos_schemes(graph, manifest, own_subjects, notes)
    known = {OWL + "Class", RDFS + "Class", OWL + "DatatypeProperty", OWL + "ObjectProperty", OWL + "Ontology",
             SH + "NodeShape", OWL + "FunctionalProperty", OWL + "InverseFunctionalProperty", RDF + "Property",
             OP + "ActionType", OWL + "AnnotationProperty", RDFS + "Datatype",
             OWL + "TransitiveProperty", OWL + "SymmetricProperty", OWL + "AsymmetricProperty",
             OWL + "ReflexiveProperty", OWL + "IrreflexiveProperty", OWL + "DeprecatedClass",
             OWL + "DeprecatedProperty", OWL + "OntologyProperty", OWL + "AllDisjointClasses"}
    # What a reasoner would use and this platform has no form for, said rather than dropped (I37).
    for left, right in sorted(((a, b) for a in class_iris for b in graph.values(a, OWL + "equivalentClass")
                               if isinstance(b, IRI) and b in new_types and b != a), key=lambda pair: pair[0].value):
        note("EQUIVALENT_CLASSES", left, f"owl:equivalentClass {right.value}: both were imported as separate object types; merge them if they are one")
    for prop in sorted(set(datatype_props) | set(object_props), key=lambda term: term.value):
        kinds = {OWL + "TransitiveProperty": "transitivity", OWL + "SymmetricProperty": "symmetry",
                 OWL + "AsymmetricProperty": "asymmetry", OWL + "ReflexiveProperty": "reflexivity",
                 OWL + "IrreflexiveProperty": "irreflexivity"}
        stated = sorted(words for kind, words in kinds.items() if kind in graph.types(prop))
        if stated:
            note("CHARACTERISTIC_NOT_CARRIED", prop, f"{', '.join(stated)} has no form here; the property was imported without it")
    read_as_skos = {iri for scheme, concepts in skos.values() for iri in [scheme, *concepts]}
    individuals = [subject for subject in graph.by_subject if isinstance(subject, IRI) and graph.types(subject) - known
                   and subject not in read_as_skos]
    if individuals:
        notes.append({"code": "INDIVIDUALS_SKIPPED", "subject": "", "message": f"{len(individuals)} typed individual(s) are data, not schema; load them through a pipeline after installing"})

    report = {
        "triples": len(triples),
        "object_types": len(manifest["object_types"]),
        "link_types": len(manifest["link_types"]),
        "action_types": len(manifest["action_types"]),
        "properties": sum(len(item.get("properties") or {}) for item in manifest["object_types"]),
        "from_platform_annotations": len(own_subjects),
        "notes": notes,
    }
    if not manifest["dependencies"]:
        manifest.pop("dependencies")
        if any(key == "dependencies" for key in _stored_keys(graph)):
            manifest["dependencies"] = []
    return ImportResult(manifest, report, skos or None,
                        {iri.value: type_id for iri, type_id in class_ids.items() if isinstance(iri, IRI)})


# ---------------------------------------------------------------------------
# SKOS concept schemes -> object types (I34)
# ---------------------------------------------------------------------------
#
# A code list is as often published in SKOS as in OWL: a skos:ConceptScheme of skos:Concepts,
# each with a preferred label and perhaps a notation. Nothing in such a file is an owl:Class,
# so the schema import made nothing of it. Each scheme becomes an object type keyed by the
# concept's local name, with the SKOS facts its concepts use as properties; the concepts
# themselves become that type's reference data when the import asks for individuals.

_SKOS_PROPERTIES = (
    ("prefLabel", SKOS + "prefLabel", "string"),
    ("notation", SKOS + "notation", "string"),
    ("altLabels", SKOS + "altLabel", "array"),
    ("definition", SKOS + "definition", "string"),
    ("broader", SKOS + "broader", "array"),
)


def _skos_schemes(graph: "_Graph", manifest: Dict[str, Any], own_subjects: set,
                  notes: List[Dict[str, Any]]) -> Dict[str, Tuple[IRI, List[IRI]]]:
    schemes = sorted((scheme for scheme in graph.subjects_of_type(SKOS + "ConceptScheme")
                      if isinstance(scheme, IRI) and scheme not in own_subjects), key=lambda term: term.value)
    if not schemes:
        return {}
    members: Dict[IRI, List[IRI]] = {scheme: [] for scheme in schemes}
    # Each scheme's top concepts, read once rather than once per concept.
    tops: Dict[Any, set] = {}
    for scheme in schemes:
        for concept in graph.values(scheme, SKOS + "hasTopConcept"):
            tops.setdefault(concept, set()).add(scheme)
    homeless = 0
    for concept in sorted(graph.subjects_of_type(SKOS + "Concept"), key=lambda term: str(getattr(term, "value", term))):
        if not isinstance(concept, IRI) or concept in own_subjects:
            continue
        owners = {scheme for predicate in ("inScheme", "topConceptOf") for scheme in graph.values(concept, SKOS + predicate)
                  if scheme in members}
        owners.update(tops.get(concept, ()))
        if not owners:
            homeless += 1
        for scheme in owners:
            members[scheme].append(concept)
    if homeless:
        notes.append({"code": "CONCEPTS_WITHOUT_SCHEME", "subject": "",
                      "message": f"{homeless} skos:Concept(s) name no scheme in this file; they were left out"})
    taken = {str(item.get("id")) for item in manifest["object_types"]}
    read: Dict[str, Tuple[IRI, List[IRI]]] = {}
    for scheme in schemes:
        concepts = members[scheme]
        if not concepts:
            continue
        type_id = _api_name(local_name(scheme.value), taken, "Scheme")
        properties: Dict[str, Any] = {"id": {"type": "string", "base_type": "string", "required": True,
                                             "description": "The concept's local name"}}
        for name, predicate, base_type in _SKOS_PROPERTIES:
            if any(graph.values(concept, predicate) for concept in concepts):
                properties[name] = {"type": _runtime_type(base_type), "base_type": base_type, "required": False}
        manifest["object_types"].append({
            "id": type_id,
            "display_name": _label(graph, scheme, SKOS + "prefLabel") or _label(graph, scheme, RDFS + "label") or local_name(scheme.value),
            "description": _label(graph, scheme, SKOS + "definition") or _label(graph, scheme, RDFS + "comment"),
            "primary_key": "id",
            "title_key": "prefLabel" if "prefLabel" in properties else "id",
            "properties": properties,
        })
        read[type_id] = (scheme, concepts)
        notes.append({"code": "SKOS_SCHEME_READ", "subject": scheme.value,
                      "message": f"concept scheme read as object type {type_id} with {len(concepts)} concept(s), "
                                 "which become its reference data when the import carries individuals"})
    return read


def _skos_rows(graph: "_Graph", concepts: List[IRI]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for concept in concepts:
        row: Dict[str, Any] = {"id": local_name(concept.value)}
        for name, predicate, base_type in _SKOS_PROPERTIES:
            if name == "broader":
                values = sorted(local_name(term.value) for term in graph.values(concept, predicate) if isinstance(term, IRI))
            elif base_type == "array":
                values = sorted({term.lexical for term in graph.values(concept, predicate) if isinstance(term, Literal)})
            else:
                values = _label(graph, concept, predicate)
            if values:
                row[name] = values
        rows.append(row)
    return rows


def _stored_keys(graph: _Graph) -> List[str]:
    keys: List[str] = []
    for subject in graph.subjects_of_type(OWL + "Ontology"):
        extra = graph.one(subject, OP + "manifest")
        if isinstance(extra, Literal) and extra.datatype == RDF_JSON:
            stored = json.loads(extra.lexical)
            if isinstance(stored, dict):
                keys.extend(stored)
    return keys


def _property_local(iri: str, type_id: str) -> str:
    name = local_name(iri)
    if iri.startswith("urn:ontology-platform:package:") and name.startswith("_link."):
        return name[len("_link."):]  # a link written under its own IRI (I70) holds its id
    prefix = f"{type_id}-"
    if type_id and name.startswith(prefix):
        return name[len(prefix):]
    if iri.startswith("urn:ontology-platform:package:") and "-" in name:
        # A property this platform wrote on the class that declares it (I52), `<Type>-<name>`:
        # a subclass's individual holds it under its own name (I59).
        return name.split("-", 1)[1]
    return name


def _runtime_type(base_type: str) -> str:
    if base_type in {"byte", "short", "integer", "long"}:
        return "integer"
    if base_type in {"float", "double", "decimal", "number"}:
        return "number"
    if base_type in {"boolean", "array", "json"}:
        return base_type
    return "string"


def _is_subclass(graph: "_Graph", candidate: IRI, ancestor_id: str, class_ids: Dict[IRI, str]) -> bool:
    """Whether the class is the type `ancestor_id` or one of its subclasses."""
    seen, frontier = set(), [candidate]
    while frontier and len(seen) < 10000:
        current = frontier.pop()
        if current in seen:
            continue
        seen.add(current)
        if class_ids.get(current) == ancestor_id:
            return True
        frontier.extend(parent for parent in graph.values(current, RDFS + "subClassOf") if isinstance(parent, IRI))
    return False


def _apply_property_shape(graph: _Graph, target: IRI, property_shape: Term, new_types: Dict[IRI, Dict[str, Any]],
                          class_ids: Dict[IRI, str], property_specs: Dict[Tuple[IRI, str], Dict[str, Any]],
                          property_names: Dict[Tuple[IRI, IRI], str], links: List[Dict[str, Any]], link_ids: set,
                          link_by_prop: Dict[IRI, Dict[str, Any]], note,
                          names_by_owner: Optional[Dict[Any, set]] = None,
                          pair_rules: Optional[List[Tuple[IRI, IRI, str, IRI]]] = None) -> None:
    path = graph.one(property_shape, SH + "path")
    if not isinstance(path, IRI):
        note("COMPLEX_PATH", target, "A property shape with a non-IRI sh:path (sequence, inverse, alternative) has no manifest form")
        return
    if _literal_value(graph.one(property_shape, SH + "deactivated") or Literal("false", XSD + "boolean")) is True:
        status = "archived"
    else:
        status = None
    target_class = graph.one(property_shape, SH + "class")
    max_count = _number(graph.one(property_shape, SH + "maxCount"))
    # sh:or (or sh:xone) of alternatives that each name only a class, or only a datatype (I67):
    # QUDT writes `sh:or ([sh:class qudt:Datatype] [sh:class qudt:EnumeratedValue])` and
    # `sh:or ([sh:datatype xsd:integer] [sh:datatype xsd:decimal])`. Classes give a link to
    # each; datatypes give the one base type that holds every alternative's values. Any other
    # union is reported as before.
    union_classes: List[IRI] = []
    union_type: Optional[str] = None
    union_carried = None
    if target_class is None and graph.one(property_shape, SH + "datatype") is None:
        for keyword in ("or", "xone"):
            head = graph.one(property_shape, SH + keyword)
            if head is None:
                continue
            alternatives = graph.items(head)

            def only(item: Term, keyword_iri: str) -> bool:
                # An alternative that says anything else (a bound, a pattern, a nested shape)
                # is not this simple union, and is reported rather than half read.
                return set((graph.by_subject.get(item) or {})) <= {keyword_iri, RDF_TYPE}

            classes = [graph.one(item, SH + "class") for item in alternatives]
            datatypes = [graph.one(item, SH + "datatype") for item in alternatives]
            if alternatives and all(isinstance(item, IRI) for item in classes) \
                    and all(only(item, SH + "class") for item in alternatives):
                union_classes, union_carried = [item for item in classes if isinstance(item, IRI)], keyword
            elif alternatives and all(isinstance(item, IRI) for item in datatypes) \
                    and all(only(item, SH + "datatype") for item in alternatives):
                for item in datatypes:
                    if isinstance(item, IRI) and base_type_for(item.value) is None:
                        # As for a datatype stated alone: read as text, and said so.
                        note("UNKNOWN_DATATYPE", path, f"sh:datatype {item.value} in a union has no base type here; read as string")
                bases = [base_type_for(item.value) or "string" for item in datatypes if isinstance(item, IRI)]
                runtime = {_runtime_type(base) for base in bases}
                widths = ("byte", "short", "integer", "long")
                if len(set(bases)) == 1:
                    union_type = bases[0]
                elif runtime == {"string"}:
                    union_type = "string"
                elif runtime == {"integer"} and set(bases) <= set(widths):
                    union_type = max(bases, key=widths.index)  # every value is a whole number
                elif runtime <= {"integer", "number"}:
                    union_type = "decimal" if "decimal" in bases or not ({"float", "double"} & set(bases)) else "double"
                if union_type is not None:
                    union_carried = keyword
            break
    if union_classes:
        for alternative in union_classes:
            if alternative not in new_types:
                note("CLASS_NOT_IMPORTED", path, f"sh:class {alternative.value} is not a class in this file")
                continue
            _link_for_class(graph, target, path, alternative, max_count, class_ids, links, link_ids, link_by_prop)
        if max_count == 1 and len(union_classes) > 1:
            note("CONSTRAINT_NOT_CARRIED", path, "sh:maxCount 1 across the union's classes: each link here allows one, "
                                                 "so together they allow one of each")
        _note_unread_on_link(graph, property_shape, path, note, union_carried)
        return
    if isinstance(target_class, IRI):
        if target_class not in new_types:
            note("CLASS_NOT_IMPORTED", path, f"sh:class {target_class.value} is not a class in this file")
            return
        _link_for_class(graph, target, path, target_class, max_count, class_ids, links, link_ids, link_by_prop)
        return
    _apply_value_shape(graph, target, path, property_shape, status, max_count, union_type, union_carried, new_types,
                       class_ids, property_specs, property_names, note, names_by_owner, pair_rules)


def _settle_fixed_values(property_specs: Dict[Tuple[IRI, str], Dict[str, Any]], note) -> None:
    """sh:hasValue with a literal (I67). On a property that holds one value here, of the
    property's own kind (QUDT gives each of its datatypes a fixed text abbreviation,
    `sh:hasValue "SI32"`), that value is required and the only one allowed. Of a list it says
    only that one of the values is this, and a value of another kind than the property's could
    never be met here; both are reported instead."""
    for spec in property_specs.values():
        fixed_values = spec.pop("_fixed_values", None)
        if not fixed_values:
            continue
        for fixed, path in fixed_values:
            kind = base_type_for(fixed.datatype) or "string"
            fits = _runtime_type(kind) == _runtime_type(property_base_type(spec)) and property_base_type(spec) not in ("array", "json")
            if fits and len(fixed_values) == 1 and "enum" not in spec:
                spec["enum"] = [_literal_value(fixed)]
                spec["required"] = True
            else:
                note("CONSTRAINT_NOT_CARRIED", path, "sh:hasValue on a list, of another kind than the property's, "
                                                     "or beside another fixed value; not imported")


def _note_unread_on_link(graph: "_Graph", property_shape: Term, path: IRI, note, carried: Optional[str]) -> None:
    """What a property shape that became links says beyond its class, which a link cannot hold."""
    for predicate in ("node", "or", "and", "xone", "not", "qualifiedValueShape", "hasValue", "in", "nodeKind"):
        if predicate != carried and graph.one(property_shape, SH + predicate) is not None:
            note("CONSTRAINT_NOT_CARRIED", path, f"sh:{predicate} has no form on a link; not imported")


def _link_for_class(graph: "_Graph", target: IRI, path: IRI, target_class: IRI, max_count: Any, class_ids: Dict[IRI, str],
                    links: List[Dict[str, Any]], link_ids: set, link_by_prop: Dict[Any, Dict[str, Any]]) -> None:
    source_id, target_id = class_ids[target], class_ids[target_class]
    existing = link_by_prop.get((path, source_id, target_id))  # type: ignore[call-overload]
    first = link_by_prop.get(path)
    if existing is None and first is not None and first["source_object_type_id"] == source_id \
            and _is_subclass(graph, target_class, first["target_object_type_id"], class_ids):
        existing = first  # the same class narrowing the property's range: one link
    if existing is None:
        # A link for each class that a shape or a restriction gives the property (I55): a
        # subclass's restriction is its own link, since a link here joins exact types.
        plain = local_name(path.value)
        link_id = _api_name(plain if first is None else f"{plain}_{source_id}_{target_id}", link_ids, "link")
        existing = {"id": link_id, "display_name": _name_of(graph, path) or plain,
                    "description": _description(graph, path),
                    "source_object_type_id": source_id, "target_object_type_id": target_id,
                    "cardinality": "MANY_TO_ONE" if max_count == 1 else "MANY_TO_MANY"}
        links.append(existing)
        link_by_prop.setdefault(path, existing)
        link_by_prop[(path, source_id, target_id)] = existing  # type: ignore[index]
    elif max_count == 1 and existing["cardinality"] == "MANY_TO_MANY":
        existing["cardinality"] = "MANY_TO_ONE"
    elif max_count == 1 and existing["cardinality"] == "ONE_TO_MANY":
        existing["cardinality"] = "ONE_TO_ONE"


def _apply_value_shape(graph: "_Graph", target: IRI, path: IRI, property_shape: Term, status: Optional[str], max_count: Any,
                       union_type: Optional[str], union_carried: Optional[str], new_types: Dict[IRI, Dict[str, Any]],
                       class_ids: Dict[IRI, str], property_specs: Dict[Tuple[IRI, str], Dict[str, Any]],
                       property_names: Dict[Tuple[IRI, IRI], str], note, names_by_owner: Optional[Dict[Any, set]],
                       pair_rules: Optional[List[Tuple[IRI, IRI, str, IRI]]]) -> None:
    name = property_names.get((target, path))
    if name is None:
        if names_by_owner is None:
            names = {owned for (owner, owned) in property_specs if owner == target}
        else:
            names = names_by_owner.setdefault(target, set())
        name = _api_name(_property_local(path.value, class_ids.get(target, "")), names, "property")
        property_names[(target, path)] = name
        property_specs[(target, name)] = {"type": "string", "base_type": "string", "required": False}
        label = _name_of(graph, path) or _label(graph, property_shape, SH + "name")
        if label and label != name:
            property_specs[(target, name)]["display_name"] = label
    spec = property_specs[(target, name)]
    datatype = graph.one(property_shape, SH + "datatype")
    if isinstance(datatype, IRI):
        stated = spec.get("base_type") if spec.get("base_type") not in (None, "string") else None
        base_type = stated or base_type_for(datatype.value)
        if base_type is None:
            note("UNKNOWN_DATATYPE", path, f"sh:datatype {datatype.value} has no base type here; read as string")
            base_type = "string"
        spec["base_type"] = base_type
        spec["type"] = _runtime_type(base_type)
    elif union_type is not None:
        spec["base_type"] = union_type
        spec["type"] = _runtime_type(union_type)
    many_json = max_count is None and isinstance(datatype, IRI) and datatype.value == RDF_JSON and spec.get("base_type") == "json"
    if (max_count is not None and max_count > 1) or many_json:
        spec["base_type"] = "array"
        spec["type"] = "array"
    min_count = _number(graph.one(property_shape, SH + "minCount"))
    if isinstance(min_count, (int, float)) and min_count >= 1:
        spec["required"] = True
    if spec.get("base_type") == "array":
        # How many values a list holds is its length here (I41).
        if isinstance(min_count, (int, float)) and min_count > 1:
            spec["min_length"] = int(min_count)
        if isinstance(max_count, (int, float)) and max_count > 1:
            spec["max_length"] = int(max_count)
    if status:
        spec["status"] = status
    for predicate, key in (("minInclusive", "minimum"), ("maxInclusive", "maximum"), ("minExclusive", "exclusive_minimum"),
                           ("maxExclusive", "exclusive_maximum"), ("minLength", "min_length"), ("maxLength", "max_length")):
        value = _number(graph.one(property_shape, SH + predicate))
        if value is not None:
            spec[key] = value
    pattern = _text(graph.one(property_shape, SH + "pattern"))
    if pattern:
        from . import pattern_rules

        flags = _text(graph.one(property_shape, SH + "flags")) or ""
        if pattern_rules.unsupported_flags(flags):
            # Matched without the flag, the pattern would test different text; it is left out
            # rather than enforced with another meaning (I28).
            note("PATTERN_FLAGS", path, f"sh:flags {pattern_rules.unsupported_flags(flags)!r} have no equivalent here (i, m, s and q do); "
                                        "the pattern is not imported")
        else:
            try:
                pattern_rules.compile_pattern(pattern, flags)
                spec["pattern"] = pattern
                if flags:
                    spec["pattern_flags"] = flags
            except re.error:
                note("BAD_PATTERN", path, "sh:pattern is not a valid regular expression; not imported")
    members = graph.one(property_shape, SH + "in")
    if members is not None:
        spec["enum"] = [_literal_value(item) for item in graph.items(members)]
    fixed = graph.one(property_shape, SH + "hasValue")
    has_value_carried = False
    if isinstance(fixed, Literal) and members is None:
        # Decided once every shape has been read (`_settle_fixed_values`), since a later shape
        # may make the property a list.
        spec.setdefault("_fixed_values", []).append((fixed, path))
        has_value_carried = True
    for key, predicate in _PAIR_PREDICATES.items():
        # Read once every property is named (I33): the other property may come later.
        for other in graph.values(property_shape, SH + predicate):
            if pair_rules is not None and isinstance(other, IRI):
                pair_rules.append((target, path, key, other))
            else:
                note("CONSTRAINT_NOT_CARRIED", path, f"sh:{predicate} names no property here; not imported")
    for predicate in ("node", "or", "and", "xone", "not", "qualifiedValueShape", "hasValue", "languageIn", "uniqueLang", "nodeKind"):
        if predicate != union_carried and not (predicate == "hasValue" and has_value_carried) \
                and graph.one(property_shape, SH + predicate) is not None:
            note("CONSTRAINT_NOT_CARRIED", path, f"sh:{predicate} has no manifest form; not imported")


# ---------------------------------------------------------------------------
# Individuals -> records (I9)
# ---------------------------------------------------------------------------
#
# A file can carry data as well as a model: `pf:apple a pf:Equity ; pf:ticker "AAPL"`. The
# schema import reports such individuals and leaves them, because data enters this platform
# through an import job and a pipeline, where it is mapped, checked and given lineage. This
# turns them into the records an import job takes (`POST /imports/json {"records": [...]}`),
# one list per class, keyed the way the schema import names properties, so a record lines up
# with the installed type's properties.

SCHEMA_TYPES = {OWL + "Class", RDFS + "Class", OWL + "DatatypeProperty", OWL + "ObjectProperty", OWL + "Ontology",
                SH + "NodeShape", SH + "PropertyShape", OWL + "FunctionalProperty", OWL + "InverseFunctionalProperty",
                RDF + "Property", OP + "ActionType", OWL + "AnnotationProperty", OWL + "TransitiveProperty",
                OWL + "SymmetricProperty", OWL + "NamedIndividual"}
MAX_RECORDS = 50000


ID_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{0,64}$")


def _same_schema(iri: str) -> str:
    """schema.org under one namespace: its context says http://, its current release https://."""
    return "http://schema.org/" + iri[len("https://schema.org/"):] if iri.startswith("https://schema.org/") else iri


def _model_link_index(triples: List[Triple], graph: "_Graph",
                      manifest: Optional[Dict[str, Any]] = None) -> Dict[Tuple[str, str, str], Tuple[str, bool]]:
    """(property IRI, source class name, target class name) -> (link type id, reversed).

    Read from the model given with the data, so a link record names the link type the schema
    import made: the inverse of an imported property maps onto that link type with its ends
    swapped. A file with no model in it gives an empty index.
    """
    if manifest is None:
        try:
            manifest = triples_to_manifest(triples, package_id="records").manifest
        except InterchangeError:
            return {}
    # Each property by its local name, read once (a link's id is the name, or the name followed
    # by its two ends when the property gives several links).
    by_name: Dict[str, List[IRI]] = {}
    for subject in graph.subjects_of_type(OWL + "ObjectProperty", RDF + "Property"):
        if isinstance(subject, IRI):
            # A link this platform wrote under `_link.<id>` (I70) is found by its id.
            by_name.setdefault(re.sub(r"^_link\.", "", local_name(subject.value)), []).append(subject)
    declared_inverse_of: Dict[Any, List[IRI]] = {}
    for other, predicates in graph.by_subject.items():
        if isinstance(other, IRI):
            for named in predicates.get(OWL + "inverseOf", []):
                declared_inverse_of.setdefault(named, []).append(other)
    index: Dict[Tuple[str, str, str], Tuple[str, bool]] = {}
    for link in manifest.get("link_types", []):
        link_id, source, target = link["id"], link["source_object_type_id"], link["target_object_type_id"]
        suffix = f"_{source}_{target}"
        core = re.sub(r"_\d+$", "", link_id)  # a number _api_name added to keep ids apart
        names = list(dict.fromkeys([link_id, core] + ([core[:-len(suffix)]] if core.endswith(suffix) else [])))
        for name in names:
            for subject in by_name.get(name, []):
                if name not in (link_id, core) and not link_id.startswith(f"{name}{suffix}"):
                    continue
                index.setdefault((_same_schema(subject.value), source, target), (link_id, False))
                inverses = [value for value in graph.values(subject, OWL + "inverseOf") if isinstance(value, IRI)]
                inverses += declared_inverse_of.get(subject, [])
                for inverse in inverses:
                    index.setdefault((_same_schema(inverse.value), target, source), (link_id, True))
    return index


NESTED_NODE = "urn:ontology-platform:nested:"


def _name_nested_nodes(triples: List[Triple]) -> List[Triple]:
    """Give each typed blank node a name made from where it sits (I54).

    Structured data nests objects without identifiers: a Product's `offers` is an Offer with no
    @id. Such a node is named after the node that refers to it and the property it is under,
    `<parent>.<property>`, numbered when one property holds several or the node is an item of
    an RDF list; a node no other refers to is `node<n>` in reading order. The name is the same
    each time the same file is read, so a reload updates the same record. The IRI also carries
    the outermost named node, so nodes under two parents of the same local name stay apart.
    Untyped blank nodes, and those typed only with the model's own vocabulary, are left as they are.
    """
    from urllib.parse import quote

    graph = _Graph(triples)
    typed = {subject for subject in graph.by_subject if isinstance(subject, BNode)
             and any(not kind.startswith((OWL, RDFS, RDF, SH, XSD, OP)) for kind in graph.types(subject) - SCHEMA_TYPES)}
    if not typed:
        return triples
    # Who refers to each blank node, and under which property. An item of an RDF list is
    # placed under the property that holds the list, with its position.
    referrers: Dict[BNode, Tuple[Any, str, int]] = {}
    for subject, predicates in graph.by_subject.items():
        for predicate, values in predicates.items():
            if predicate in (RDF + "first", RDF + "rest"):
                continue
            nodes = [value for value in values if isinstance(value, BNode) and value in graph.by_subject]
            for position, value in enumerate(nodes):
                if value in referrers:
                    continue
                if RDF + "first" in graph.by_subject.get(value, {}):
                    cell, index, seen = value, 1, set()
                    while isinstance(cell, BNode) and cell not in seen and index <= MAX_RECORDS:
                        seen.add(cell)
                        item = graph.one(cell, RDF + "first")
                        if isinstance(item, BNode) and item not in referrers:
                            referrers[item] = (subject, predicate, index)
                        cell, index = graph.one(cell, RDF + "rest"), index + 1
                    continue
                referrers[value] = (subject, predicate, position + 1 if len(nodes) > 1 else 0)
    names: Dict[BNode, Tuple[str, str]] = {}
    loose = [0]

    def name(node: BNode, path: Tuple[BNode, ...]) -> Tuple[str, str]:
        """(the outermost named node's IRI, the dotted path from it)."""
        if node in names:
            return names[node]
        found = referrers.get(node)
        if found is None or node in path or len(path) > MAX_DEPTH:
            loose[0] += 1
            names[node] = ("", f"node{loose[0]}")
            return names[node]
        parent, predicate, position = found
        root, head = name(parent, path + (node,)) if isinstance(parent, BNode) else (parent.value, local_name(parent.value))
        names[node] = (root, f"{head}.{local_name(predicate)}" + (f".{position}" if position else ""))
        return names[node]

    for node in sorted(typed, key=lambda term: term.label):
        name(node, ())
    renamed = {node: IRI(f"{NESTED_NODE}{quote(root, safe='')}#{text}") for node, (root, text) in names.items()
               if node in typed or any(child in typed for child, (parent, _, _) in referrers.items() if parent == node)}

    def swap(term: Term) -> Term:
        return renamed.get(term, term) if isinstance(term, BNode) else term

    return [(swap(subject), predicate, swap(obj)) for subject, predicate, obj in triples]


_SCHEMA_KINDS = {OWL + "Class", RDFS + "Class", OWL + "ObjectProperty", OWL + "DatatypeProperty", RDF + "Property",
                 OWL + "Restriction", OWL + "Ontology", SH + "NodeShape", SH + "PropertyShape"}
_SCHEMA_PREDICATES = {RDFS + "subClassOf", RDFS + "domain", RDFS + "range", RDFS + "subPropertyOf", OWL + "inverseOf",
                      SH + "property", SH + "targetClass"}


def _declares_schema(triples: List[Triple]) -> bool:
    """Whether data also says something about the model: a class, a property, a shape."""
    return any(predicate.value in _SCHEMA_PREDICATES
               or (predicate.value == RDF_TYPE and isinstance(obj, IRI) and obj.value in _SCHEMA_KINDS)
               for _, predicate, obj in triples)


def read_records_model(model: List[Triple]) -> Tuple[List[Triple], Optional[Dict[str, Any]], Optional[Dict[str, str]]]:
    """A model for `triples_to_records`, read ahead so a caller can keep it (I69): its
    statements with schema.org's two namespaces as one, as `triples_to_records` reads them,
    and the manifest and class ids they give, or None where they give none. `triples_to_records`
    reads the model again with the data when the data says something about the model itself."""
    same = [tuple(IRI(_same_schema(term.value)) if isinstance(term, IRI) else term for term in triple) for triple in model]
    if not same:
        return same, None, None  # type: ignore[return-value]
    try:
        result = triples_to_manifest(same, package_id="records")  # type: ignore[arg-type]
    except InterchangeError:
        return same, None, None  # type: ignore[return-value]
    return same, result.manifest, result.class_ids or {}  # type: ignore[return-value]


def triples_to_records(triples: List[Triple], *, id_prefix: str = "", model: Optional[List[Triple]] = None,
                       manifest: Optional[Dict[str, Any]] = None, class_ids: Optional[Dict[str, str]] = None,
                       as_objects: bool = True, several_out: Optional[set] = None) -> Dict[str, Any]:
    """The individuals of `triples` as records, and the references between them as link rows.

    `model`, when given, is the model the data was written against, read from its own files
    (I57): its links name the link rows and its hierarchy lets a subclass's individual use a
    superclass's link. Its own individuals are not records.
    """
    if not ID_PREFIX_PATTERN.match(id_prefix or ""):
        raise InterchangeError("id_prefix may hold up to 64 letters, digits, '_', '.', ':' or '-'")
    # schema.org's two namespaces read as one (its context says http, its release https), in the
    # data and the model alike, so classes, hierarchy and links meet whichever one each uses.
    def same(term: Term) -> Term:
        return IRI(_same_schema(term.value)) if isinstance(term, IRI) else term

    triples = [(same(subject), same(predicate), same(obj)) for subject, predicate, obj in _name_nested_nodes(triples)]
    graph = _Graph(triples)
    if model:
        schema_triples = [(same(subject), same(predicate), same(obj)) for subject, predicate, obj in list(model)] + triples
        schema_graph = _Graph(schema_triples)
    else:
        schema_triples, schema_graph = triples, graph
    # The model, read once: its links name the link rows, and its type ids name the record
    # classes, so a record lands on the type the model gave its class even where two classes
    # share a local name (I64). A class the model has no type for is named as before.
    if manifest is None or class_ids is None or (model and _declares_schema(triples)):
        # A manifest read ahead from the model alone (`read_records_model`) is the model's
        # unless the data adds to it; then the two are read together, as without one.
        try:
            model_result: Optional[ImportResult] = triples_to_manifest(schema_triples, package_id="records")
        except InterchangeError:
            model_result = None
        if model_result is not None:
            manifest, class_ids = model_result.manifest, model_result.class_ids
    known = {_same_schema(iri): type_id for iri, type_id in (class_ids or {}).items()}
    class_iris = {subject for subject in graph.subjects_of_type(OWL + "Class", RDFS + "Class") if isinstance(subject, IRI)}
    taken: set = set(known.values())
    class_names: Dict[str, str] = dict(known)

    def class_name(iri: str) -> str:
        if iri not in class_names:
            class_names[iri] = _api_name(local_name(iri), taken, "Type")
        return class_names[iri]

    individuals = [subject for subject in graph.by_subject if isinstance(subject, IRI)
                   and (graph.types(subject) - SCHEMA_TYPES) and subject not in class_iris]
    # Classes are named in IRI order, as a model names them, whether the data declares them or
    # only uses them; naming them as individuals meet them could swap two that share a name (I64).
    used = {kind for subject in individuals for kind in graph.types(subject) - SCHEMA_TYPES}
    for iri in sorted({term.value for term in class_iris} | used):
        class_name(iri)
    if len(individuals) > MAX_RECORDS:
        raise InterchangeError(f"More than {MAX_RECORDS} individuals; split the file")
    notes = []
    # An object id is the individual's local name, after the prefix. Two IRIs in different
    # namespaces can share a local name; the later one is numbered rather than overwriting
    # the first, and the report says so.
    ids: Dict[IRI, str] = {}
    used_ids: set = set()
    for subject in sorted(individuals, key=lambda term: term.value):
        base = f"{id_prefix}{_record_id(subject.value)}"
        candidate, suffix = base, 2
        while candidate in used_ids:
            candidate, suffix = f"{base}_{suffix}", suffix + 1
        if candidate != base:
            notes.append({"code": "ID_COLLISION", "subject": subject.value,
                          "message": f"Another individual already has the id {base!r}; this one is {candidate!r}"})
        used_ids.add(candidate)
        ids[subject] = candidate
    # `manifest`, when the caller has just read the same triples as a model, saves reading them twice.
    link_index = _model_link_index(schema_triples, schema_graph, manifest)

    ancestry: Dict[str, List[str]] = {}

    def with_ancestors(type_iri: str) -> List[str]:
        if type_iri not in ancestry:
            ancestry[type_iri] = _ancestors(type_iri)
        return ancestry[type_iri]

    def _ancestors(type_iri: str) -> List[str]:
        # An individual typed with a subclass takes part in its superclasses' links.
        names, seen, stack = [], set(), [_same_schema(type_iri)]
        while stack:
            current = stack.pop(0)
            if current in seen:
                continue
            seen.add(current)
            names.append(class_name(current))
            stack.extend(parent.value for parent in schema_graph.values(IRI(current), RDFS + "subClassOf") if isinstance(parent, IRI))
        return names

    def find_link(predicate: str, source_type: str, target_type: str) -> Optional[Tuple[str, bool]]:
        predicate = _same_schema(predicate)
        for source in with_ancestors(source_type):
            for target in with_ancestors(target_type):
                found = link_index.get((predicate, source, target))
                if found is not None:
                    return found
        return None
    several_types: List[str] = []
    several_values: set = several_out if several_out is not None else set()
    lexical_forms: Dict[Tuple[str, str, str], str] = {}

    def _one_type(kinds: List[str], subject: IRI) -> List[str]:
        """An object here has one type, so an individual of several classes gives one record (I64):
        of the classes it is typed with, the most specific (no other of them is its subclass),
        and of several such one the model has a type for before one it has not (an individual
        FIBO also types with another ontology's class lands on FIBO's), then the first by name;
        the others are reported."""
        if len(kinds) < 2:
            return kinds
        named = {kind: set(with_ancestors(kind)[1:]) for kind in kinds}
        specific = [kind for kind in kinds if not any(class_name(kind) in named[other] for other in kinds if other != kind)]
        chosen = sorted(specific or kinds, key=lambda kind: (class_name(kind) not in model_types, class_name(kind)))[:1]
        if len(specific) > 1:
            several_types.append(f"{ids[subject]} ({', '.join(sorted(class_name(kind) for kind in specific))})")
        return chosen

    model_types = {item["id"] for item in (manifest or {}).get("object_types") or []}
    # Each individual's types, chosen once, so a link's target is matched on the type its own
    # record has, not on a type it was not given.
    typed: Dict[IRI, List[str]] = {}
    for subject in sorted(individuals, key=lambda term: term.value):
        kinds = sorted(graph.types(subject) - SCHEMA_TYPES)
        # Reference data keeps a row in each class (a code list's entry may be in two); an
        # object has one type.
        typed[subject] = _one_type(kinds, subject) if as_objects else kinds
    records: Dict[str, List[Dict[str, Any]]] = {}
    links: Dict[str, List[Dict[str, Any]]] = {}
    link_seen: set = set()
    unmatched_links: Dict[str, int] = {}
    untyped_values = 0
    for subject in sorted(individuals, key=lambda term: term.value):
        for type_iri in typed[subject]:
            owner = class_name(type_iri)
            record: Dict[str, Any] = {"id": ids[subject], "_iri": subject.value}
            for predicate, values in sorted(graph.by_subject[subject].items()):
                if predicate == RDF_TYPE:
                    continue
                local = _property_local(predicate, owner)
                if local == "id" and len(values) == 1 and isinstance(values[0], Literal) \
                        and values[0].lexical in (record["id"], _record_id(subject.value)):
                    # The object's own id, as this platform's export writes it (I59): the
                    # record's id already, not a second property (I65).
                    continue
                key = _api_name(local, {"id", "_iri"}, "property")
                converted = []
                for value in values:
                    if isinstance(value, Literal):
                        converted.append(_literal_value(value))
                    elif isinstance(value, IRI):
                        converted.append(ids.get(value, value.value))
                        if value in ids:
                            matches = [found for target_type in typed[value]
                                       if (found := find_link(predicate, type_iri, target_type)) is not None]
                            if not matches:
                                unmatched_links[predicate] = unmatched_links.get(predicate, 0) + 1
                            for found in matches:
                                link_id, swapped = found
                                source_id, target_id = (ids[value], ids[subject]) if swapped else (ids[subject], ids[value])
                                if (link_id, source_id, target_id) not in link_seen:
                                    link_seen.add((link_id, source_id, target_id))
                                    links.setdefault(link_id, []).append({"source_id": source_id, "target_id": target_id})
                    else:
                        untyped_values += 1
                record[key] = converted[0] if len(converted) == 1 else converted
                if len(converted) == 1 and isinstance(values[0], Literal):
                    lexical_forms[(owner, record["id"], key)] = values[0].lexical  # the text as written (I68)
                if len(converted) > 1:
                    # Several values, as opposed to one value that is itself a list (an rdf:JSON
                    # array): only these are cut to one below.
                    several_values.add((owner, record["id"], key))
            records.setdefault(owner, []).append(record)
    if as_objects and manifest:
        # A property the model gives one value, given several in the data (FIBO gives a
        # currency two numeric codes): the first in order is kept, as for reference data
        # (I58), so the record loads; the holders are reported (I64).
        declared = {item["id"]: item.get("properties") or {} for item in manifest.get("object_types") or []}
        for owner, rows in sorted(records.items()):
            specs, key = declared.get(owner) or {}, next((item.get("primary_key") for item in manifest.get("object_types") or []
                                                         if item["id"] == owner), None)
            several: Dict[str, List[str]] = {}
            as_text: Dict[str, List[str]] = {}
            for row in rows:
                for name, value in list(row.items()):
                    if ((owner, row.get("id"), name) in several_values and name in specs and name != key
                            and property_base_type(specs[name]) != "array"):
                        if not value:
                            row.pop(name)
                            continue
                        row[name] = sorted(value, key=str)[0]
                        several.setdefault(name, []).append(str(row.get("id")))
                    value = row.get(name)
                    if (name in specs and name != key and isinstance(value, (bool, int, float)) and "enum" not in specs[name]
                            and property_base_type(specs[name]) not in ("array", "json")
                            and _runtime_type(property_base_type(specs[name])) == "string"):
                        # A boolean or a number where the model's property is text (SOSA's
                        # hasSimpleResult has no range, and an example gives `true`): written as
                        # its text, which loses nothing, rather than failing the file (I68).
                        row[name] = lexical_forms.get((owner, row.get("id"), name)) or (
                            ("true" if value else "false") if isinstance(value, bool) else str(value))
                        as_text.setdefault(name, []).append(str(row.get("id")))
            for name, holders in sorted(as_text.items()):
                notes.append({"code": "VALUE_AS_TEXT", "subject": owner,
                              "message": f"{len(holders)} individual(s) ({', '.join(holders[:5])}) give {name} a boolean or a "
                                         "number, where the model gives it text; written as text"})
            for name, holders in sorted(several.items()):
                notes.append({"code": "SEVERAL_VALUES", "subject": owner,
                              "message": f"{len(holders)} individual(s) ({', '.join(holders[:5])}) give several values of {name}, "
                                         "which holds one; the first in order was kept"})
    if several_types:
        notes.append({"code": "SEVERAL_TYPES", "subject": "",
                      "message": f"{len(several_types)} individual(s) are of several unrelated classes, and an object here has one type; "
                                 f"each became a record of the first by name: {', '.join(several_types[:5])}"})
    if untyped_values:
        notes.append({"code": "BLANK_NODE_VALUES", "subject": "", "message": f"{untyped_values} value(s) were blank nodes, which have no record form; left out"})
    for predicate, count in sorted(unmatched_links.items()):
        notes.append({"code": "LINK_NOT_IN_MODEL", "subject": predicate,
                      "message": f"{count} reference(s) through this property match no link type in the file's model; kept as record values only"})
    for rows in links.values():
        rows.sort(key=lambda row: (row["source_id"], row["target_id"]))
    return {"records": records, "counts": {name: len(rows) for name, rows in records.items()},
            "links": links, "link_counts": {name: len(rows) for name, rows in links.items()},
            "individuals": len(individuals), "notes": notes}


# ---------------------------------------------------------------------------
# JSON Schema -> manifest (I7)
# ---------------------------------------------------------------------------
#
# Most Python and TypeScript projects never write OWL; they already have JSON Schema,
# because Pydantic (`Model.model_json_schema()`), FastAPI and most API tools emit it. The
# validation vocabulary of JSON Schema 2020-12 (draft-bhutton-json-schema-validation-00)
# names the same value rules a property here declares -- `enum`, `const`, `minimum`,
# `maximum`, `minLength`, `maxLength`, `pattern`, `required` -- and `format` `date` and
# `date-time` name the two temporal base types. A definition that is an object becomes an
# object type; a property that refers to another object definition becomes a link.

_JSON_TYPES = {"string": "string", "integer": "integer", "number": "double", "boolean": "boolean",
               "object": "json", "array": "array"}


def _definitions(document: Dict[str, Any]) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    for key in ("$defs", "definitions"):
        if isinstance(document.get(key), dict):
            found.update(document[key])
    # An OpenAPI document's schemas (I73), so a service's API description is a model too.
    components = document.get("components")
    if isinstance(components, dict) and isinstance(components.get("schemas"), dict):
        found.update(components["schemas"])
    for name, schema in _operation_schemas(document).items():
        found.setdefault(name, schema)
    return found


_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def _operation_schemas(document: Dict[str, Any]) -> Dict[str, Any]:
    """The objects an OpenAPI operation's JSON request or success response declares inline
    (I75), each a definition named after the operation: `<operationId>Request`, or
    `<operationId>Response` (a list's items, for a response that is a list). 103 of 470 public
    OpenAPI descriptions define every body this way and have no `components.schemas`. A body
    that refers to a schema is that schema, already read; two bodies alike are one definition."""
    if not isinstance(document.get("paths"), dict) or not ("openapi" in document or "swagger" in document):
        return {}
    found: Dict[str, Any] = {}
    seen: Dict[str, str] = {}

    def json_schema(content: Any) -> Any:
        if not isinstance(content, dict):
            return None
        for media, entry in sorted(content.items()):
            if isinstance(entry, dict) and "json" in str(media).lower():
                return entry.get("schema")
        return None

    def add(name: str, schema: Any) -> None:
        if isinstance(schema, dict) and schema.get("type") == "array" and isinstance(schema.get("items"), dict):
            schema = schema["items"]
        if not _is_object_schema(schema) or "$ref" in schema:
            return
        canonical = json.dumps(schema, sort_keys=True, default=str)
        if canonical in seen or name in found:
            return
        seen[canonical] = name
        found[name] = schema

    for path, item in sorted(document["paths"].items(), key=lambda pair: str(pair[0])):
        if not isinstance(item, dict):
            continue
        for method in _METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            base = str(operation.get("operationId") or f"{method}_{path}")
            body = operation.get("requestBody")
            add(f"{base}Request", json_schema(body.get("content")) if isinstance(body, dict) else None)
            for parameter in operation.get("parameters") if isinstance(operation.get("parameters"), list) else []:
                if isinstance(parameter, dict) and parameter.get("in") == "body":  # Swagger 2.0
                    add(f"{base}Request", parameter.get("schema"))
            responses = operation.get("responses") if isinstance(operation.get("responses"), dict) else {}
            for status, response in sorted(responses.items(), key=lambda pair: str(pair[0])):
                if str(status).startswith("2") and isinstance(response, dict):
                    add(f"{base}Response", json_schema(response.get("content")) or response.get("schema"))
                    break
    return found


def _ref_name(ref: Any) -> Optional[str]:
    if isinstance(ref, str):
        match = re.match(r"^#/(?:\$defs|definitions|components/schemas)/(.+)$", ref)
        if match:
            return match.group(1).replace("~1", "/").replace("~0", "~")
    return None


def _flatten_all_of(schema: Any, definitions: Dict[str, Any], depth: int = 0, seen: Optional[set] = None,
                    memo: Optional[Dict[str, Any]] = None) -> Any:
    """An object schema composed with `allOf` (I72), as one object: the properties and required
    keys of every part that is an object, the part's own or a definition's by `$ref` (through a
    definition that only names another), the first part to declare a key giving its schema.
    This is how JSON Schema writes one type extending another (`allOf: [{$ref: Base},
    {properties: ...}]`), and how 81 of SchemaStore's schemas write their root. A part that is
    not an object (a condition, a `not`) adds no property. Each definition is flattened once
    (`memo`), so a schema whose parts share definitions costs what its definitions do.

    An object schema that names a definition with `$ref` beside properties of its own
    (`{"$ref": "#/definitions/configuration", "properties": {"pulls": ...}}`, as 28 of
    SchemaStore's schemas write 215 times) is read as both, as JSON Schema 2019-09 and later
    read it, so the referenced definition's properties are not lost (I78)."""
    if isinstance(schema, dict) and isinstance(schema.get("$ref"), str) and isinstance(schema.get("properties"), dict) \
            and depth <= MAX_DEPTH:
        parts = schema.get("allOf") if isinstance(schema.get("allOf"), list) else []
        schema = {**{key: value for key, value in schema.items() if key not in ("$ref", "allOf")},
                  "allOf": [{"$ref": schema["$ref"]}, *parts]}
    if not isinstance(schema, dict) or not isinstance(schema.get("allOf"), list) or depth > MAX_DEPTH:
        return schema
    seen = set() if seen is None else seen
    memo = {} if memo is None else memo
    merged: Dict[str, Any] = {key: value for key, value in schema.items() if key != "allOf"}
    properties: Dict[str, Any] = dict(merged.get("properties") or {}) if isinstance(merged.get("properties"), dict) else {}
    required: List[Any] = list(merged.get("required") or []) if isinstance(merged.get("required"), list) else []
    composed = False
    for part in schema["allOf"]:
        name = _ref_name(part.get("$ref")) if isinstance(part, dict) else None
        hops = 0
        while name is not None and hops < MAX_DEPTH and name in definitions and isinstance(definitions[name], dict) \
                and "properties" not in definitions[name] and "allOf" not in definitions[name] \
                and _ref_name(definitions[name].get("$ref")) is not None:
            name, hops = _ref_name(definitions[name].get("$ref")), hops + 1  # an alias of another definition
        if name is not None:
            if name in seen or name not in definitions:
                continue
            if name not in memo:
                memo[name] = _flatten_all_of(definitions[name], definitions, depth + 1, seen | {name}, memo)
            part = memo[name]
        else:
            part = _flatten_all_of(part, definitions, depth + 1, seen, memo)
        if not isinstance(part, dict) or not isinstance(part.get("properties"), dict):
            continue
        composed = True
        for key, value in part["properties"].items():
            properties.setdefault(key, value)
        part_required = part.get("required")
        if isinstance(part_required, list):
            required.extend(item for item in part_required if isinstance(item, (str, int)) and item not in required)
    if not composed:
        return schema
    merged["properties"] = properties
    if required:
        merged["required"] = required
    merged.setdefault("type", "object")
    return merged


def _is_object_schema(schema: Any) -> bool:
    return isinstance(schema, dict) and (schema.get("type") == "object" or isinstance(schema.get("properties"), dict)) \
        and isinstance(schema.get("properties"), dict)


def _list_root(document: Any) -> Optional[Dict[str, Any]]:
    """The object each entry of a document is, when the schema's root is a list of objects
    declared in place (`{"type": "array", "items": {"properties": ...}}`, as pre-commit's
    hooks file and S3's CORS rules are): it is the root type, named as a root object is (I77)."""
    if isinstance(document, dict) and document.get("type") == "array" and not _is_object_schema(document) \
            and _is_object_schema(document.get("items")):
        return document["items"]
    return None


def _root_key(document: Any, package_id: str) -> str:
    """The name the schema's root object goes by in the layout: its `title`, else the package
    id, and `<name>_root` when a definition already has that name, so the two stay two types
    and the records converter finds the root by the same name (review 9)."""
    name = str((document.get("title") if isinstance(document, dict) else None) or package_id)
    return f"{name}_root" if name in _definitions(document if isinstance(document, dict) else {}) else name


def _list_root_ref(document: Any) -> Optional[str]:
    """The definition each entry is, when the root is a list of references (`items: {$ref}`)."""
    if isinstance(document, dict) and document.get("type") == "array" and isinstance(document.get("items"), dict):
        return _ref_name(document["items"].get("$ref"))
    return None


def jsonschema_to_manifest(document: Dict[str, Any], *, package_id: str,
                           layout: Optional[Dict[str, Dict[str, Any]]] = None) -> ImportResult:
    """`layout`, when given, is filled with how each definition's JSON keys map onto the
    manifest, by definition name: `type_id`, `properties` (JSON key -> property name),
    `links` (JSON key -> (link id, target definition name, many)) and `primary_key`. The
    instance converter (I15) reads JSON data with it, so it names things exactly as the
    import did."""
    if not isinstance(document, dict):
        raise InterchangeError("A JSON Schema must be a JSON object")
    raw_definitions = _definitions(document)
    raw_root = document
    root_key = _root_key(document, package_id)
    from_operations = sorted(name for name, body in _operation_schemas(document).items() if raw_definitions.get(name) is body)
    memo: Dict[str, Any] = {}
    definitions = {name: memo[name] if name in memo else memo.setdefault(name, _flatten_all_of(schema, raw_definitions, 0, {name}, memo))
                   for name, schema in raw_definitions.items()}
    document = _flatten_all_of(document, raw_definitions, 0, None, memo)
    notes: List[Dict[str, str]] = []

    def note(code: str, subject: str, message: str) -> None:
        notes.append({"code": code, "subject": subject, "message": message})

    objects: List[Tuple[str, Dict[str, Any]]] = [(name, schema) for name, schema in definitions.items() if _is_object_schema(schema)]
    if _is_object_schema(document):
        objects.insert(0, (root_key, document))
    elif _list_root(document) is not None:
        entry = dict(_list_root(document) or {})
        for key in ("title", "description"):
            if document.get(key) and not entry.get(key):
                entry[key] = document[key]
        objects.insert(0, (root_key, entry))
        note("LIST_ROOT_READ", root_key,
             "The schema's root is a list of objects: each entry is an object of this type")
    taken: set = set()
    type_ids: Dict[str, str] = {}
    for name, _schema in objects:
        type_ids[name] = _api_name(name, taken, "Type")

    def resolve(schema: Any, depth: int = 0) -> Tuple[Any, bool]:
        """Follow references to non-object definitions; unwrap a nullable anyOf/oneOf. Returns (schema, nullable)."""
        nullable = False
        while isinstance(schema, dict) and depth < MAX_DEPTH:
            depth += 1
            branches = schema.get("anyOf") or schema.get("oneOf")
            if isinstance(branches, list):
                real = [branch for branch in branches if not (isinstance(branch, dict) and branch.get("type") == "null")]
                if len(real) == 1 and len(real) < len(branches):
                    nullable = True
                    merged = {k: v for k, v in schema.items() if k not in ("anyOf", "oneOf")}
                    schema = {**real[0], **{k: v for k, v in merged.items() if k in ("title", "description", "default")}}
                    continue
                return schema, nullable
            parts = schema.get("allOf")
            if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict) and "$ref" in parts[0] and "$ref" not in schema:
                # `allOf: [{$ref: X}]`, how many generators write a reference that carries a
                # description of its own: the reference itself (I72).
                schema = {**{k: v for k, v in schema.items() if k != "allOf"}, "$ref": parts[0]["$ref"]}
                continue
            name = _ref_name(schema.get("$ref"))
            if name is not None and name not in type_ids and name in definitions:
                extra = {k: v for k, v in schema.items() if k != "$ref"}
                schema = {**definitions[name], **extra}
                continue
            break
        return schema, nullable

    object_types: List[Dict[str, Any]] = []
    link_types: List[Dict[str, Any]] = []
    link_ids: set = set()
    for name, schema in objects:
        type_id = type_ids[name]
        required = {str(item) for item in (schema.get("required") if isinstance(schema.get("required"), list) else [])
                    if isinstance(item, (str, int))}
        properties: Dict[str, Any] = {}
        prop_names: set = set()
        entry_layout: Dict[str, Any] = {"type_id": type_id, "properties": {}, "links": {}, "primary_key": None}
        if layout is not None:
            layout[name] = entry_layout
        for raw_name, raw in (schema.get("properties") or {}).items():
            prop, nullable = resolve(raw)
            # OpenAPI 3.0 writes "may be null" as `nullable: true` beside the type (I73).
            nullable = nullable or (isinstance(prop, dict) and prop.get("nullable") is True)
            if not isinstance(prop, dict):
                prop = {}
            target = _ref_name(prop.get("$ref"))
            items = prop.get("items") if isinstance(prop.get("items"), dict) else None
            if items is not None and "$ref" not in items and isinstance(items.get("allOf"), list) and len(items["allOf"]) == 1 \
                    and isinstance(items["allOf"][0], dict) and "$ref" in items["allOf"][0]:
                items = {**{k: v for k, v in items.items() if k != "allOf"}, "$ref": items["allOf"][0]["$ref"]}  # as for a value (I72)
            items_target = _ref_name(items.get("$ref")) if items else None
            if target in type_ids or (prop.get("type") == "array" and items_target in type_ids):
                many = target not in type_ids
                link_id = _api_name(str(raw_name), link_ids, "link")
                link_types.append({"id": link_id, "display_name": str(prop.get("title") or raw_name),
                                   "description": prop.get("description"), "source_object_type_id": type_id,
                                   "target_object_type_id": type_ids[items_target if many else target],
                                   "cardinality": "MANY_TO_MANY" if many else "MANY_TO_ONE"})
                entry_layout["links"][str(raw_name)] = (link_id, items_target if many else target, many)
                continue
            if isinstance(prop.get("anyOf") or prop.get("oneOf"), list):
                note("UNION_TYPE", f"{name}.{raw_name}", "A choice between several schemas has no single base type; read as json")
            json_type = prop.get("type")
            if isinstance(json_type, list):
                kinds = [kind for kind in json_type if kind != "null"]
                nullable = nullable or len(kinds) < len(json_type)
                json_type = kinds[0] if len(kinds) == 1 else None
            def kind_of(value: Any) -> str:
                return ("boolean" if isinstance(value, bool) else "integer" if isinstance(value, int) else
                        "number" if isinstance(value, float) else "string" if isinstance(value, str) else "json")

            if json_type is None and isinstance(prop.get("enum"), list) and prop["enum"]:
                # The values' one kind, integers and decimals being numbers; values of several
                # kinds (CSS Lint's `[2, true, false]`) have none, and are read as json (I76).
                kinds_seen = {kind_of(value) for value in prop["enum"] if value is not None}
                if kinds_seen == {"integer", "number"}:
                    kinds_seen = {"number"}
                json_type = next(iter(kinds_seen)) if len(kinds_seen) == 1 and kinds_seen != {"json"} else None
            if json_type is None and "const" in prop and prop["const"] is not None:
                json_type = None if kind_of(prop["const"]) == "json" else kind_of(prop["const"])
            base_type = _JSON_TYPES.get(str(json_type), "json")
            if base_type == "string" and prop.get("format") == "date":
                base_type = "date"
            elif base_type == "string" and prop.get("format") in ("date-time", "datetime"):
                base_type = "timestamp"
            property_name = _api_name(str(raw_name), prop_names, "property")
            spec: Dict[str, Any] = {"type": _runtime_type(base_type), "base_type": base_type,
                                    "required": str(raw_name) in required and not nullable}
            if prop.get("title") and prop["title"] != raw_name:
                spec["display_name"] = str(prop["title"])
            if prop.get("description"):
                spec["description"] = str(prop["description"])
            for source, target_key in (("minimum", "minimum"), ("maximum", "maximum"), ("exclusiveMinimum", "exclusive_minimum"),
                                       ("exclusiveMaximum", "exclusive_maximum"), ("minLength", "min_length"), ("maxLength", "max_length")):
                value = prop.get(source)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    spec[target_key] = value
            # Draft 4 wrote an exclusive bound as `exclusiveMinimum: true` beside `minimum`.
            for flag, bound in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
                if prop.get(flag) is True and bound in spec:
                    spec[f"exclusive_{bound}"] = spec.pop(bound)
            if isinstance(prop.get("enum"), list) and prop["enum"]:
                spec["enum"] = list(prop["enum"])
            elif "const" in prop:
                spec["enum"] = [prop["const"]]
            if isinstance(prop.get("pattern"), str):
                try:
                    re.compile(prop["pattern"])
                    spec["pattern"] = prop["pattern"]
                except re.error:
                    note("BAD_PATTERN", f"{name}.{raw_name}", "The pattern is not a regular expression this platform can run; not imported")
            if base_type == "array":
                # A list's length is its number of items (I41).
                for keyword, key in (("minItems", "min_length"), ("maxItems", "max_length")):
                    if isinstance(prop.get(keyword), int) and not isinstance(prop.get(keyword), bool):
                        spec[key] = prop[keyword]
            for keyword in ("multipleOf", "uniqueItems", "minItems", "maxItems"):
                if keyword in prop and not (base_type == "array" and keyword in ("minItems", "maxItems")):
                    note("CONSTRAINT_NOT_CARRIED", f"{name}.{raw_name}", f"{keyword} has no manifest form; not imported")
            if isinstance(prop.get("format"), str) and prop["format"] not in ("date", "date-time", "datetime"):
                note("FORMAT_NOT_CARRIED", f"{name}.{raw_name}",
                     f"format {prop['format']} is not checked here; the property was imported as plain {base_type}")
            if _ref_name(prop.get("$ref")) and _ref_name(prop.get("$ref")) not in definitions:
                note("UNRESOLVED_REF", f"{name}.{raw_name}", f"{prop['$ref']} is not defined in this file; read as json")
            properties[property_name] = spec
            entry_layout["properties"][str(raw_name)] = property_name
        primary_key = None
        for candidate in ("id", f"{type_id[:1].lower()}{type_id[1:]}Id", f"{type_id.lower()}_id", "key", "code", "symbol"):
            spec = properties.get(candidate)
            if spec and spec["base_type"] in {"string", "integer", "long"} and spec.get("required"):
                primary_key = candidate
                note("PRIMARY_KEY_GUESSED", f"{name}.{candidate}", "JSON Schema has no notion of a key; this required property was chosen. Change it before publishing if it is wrong")
                break
        if primary_key is None:
            # As for OWL (I10): a type with no key is given `id`, which the instance converter
            # fills with a stable id when the data has none.
            if "id" not in properties:
                properties["id"] = {"type": "string", "base_type": "string", "required": True}
                primary_key = "id"
                note("KEY_ADDED", name, "No required id, key, code or symbol property; added property `id` as the primary key")
            else:
                note("NO_PRIMARY_KEY", name, "The property `id` is not required, so it was not taken as the key; set a primary key after import")
        entry_layout["primary_key"] = primary_key
        title_key, guessed = choose_title_key(properties, primary_key)
        if guessed:
            note("TITLE_KEY_GUESSED", name, f"`{title_key}` was taken as the property lists show for an object")
        # The definitions an `allOf` extends are its parents (I52), so the export writes what
        # it inherits once, on the parent.
        raw = raw_root if schema is document else raw_definitions.get(name)
        parents = [type_ids[ref] for ref in (_ref_name(part.get("$ref")) for part in (raw or {}).get("allOf") or []
                                              if isinstance(part, dict)) if ref in type_ids and type_ids[ref] != type_id] \
            if isinstance(raw, dict) and isinstance(raw.get("allOf"), list) else []
        object_types.append({"id": type_id, "display_name": str(schema.get("title") or name),
                             "description": schema.get("description"), "properties": properties, "primary_key": primary_key,
                             **({"title_key": title_key} if title_key else {}),
                             **({"parents": list(dict.fromkeys(parents))} if parents else {})})
    if from_operations:
        note("OPERATION_BODIES_READ", ", ".join(from_operations)[:200],
             f"{len(from_operations)} request or response bodies declared inline in the API's operations were read as types, "
             "named after their operations")
    skipped = [name for name, schema in definitions.items() if name not in type_ids]
    if skipped:
        note("DEFINITIONS_INLINED", ", ".join(sorted(skipped))[:200], "Definitions that are not objects (enums, scalars) were read into the properties that use them")
    manifest = {"schema_version": 1, "package_id": package_id, "object_types": object_types, "link_types": link_types, "action_types": []}
    report = {"object_types": len(object_types), "link_types": len(link_types), "action_types": 0,
              "properties": sum(len(item["properties"]) for item in object_types), "from_platform_annotations": 0, "notes": notes}
    return ImportResult(manifest, report)


# ---------------------------------------------------------------------------
# JSON instances -> records (I15)
# ---------------------------------------------------------------------------
#
# A project with a JSON Schema usually has its data as JSON too: what Pydantic's
# `model_dump()` writes, nested objects and all. This turns that data into the same shape the
# RDF converter gives (I9, I11): records per object type and link rows per link type, named
# exactly as the schema import named them, so a pipeline maps them onto the installed types.
# A nested object becomes a record of its own type and a link row; a key in place of a
# nested object becomes a link row alone.


def _reads_as_document(instances: Dict[str, Any], root: Dict[str, Any], layout: Dict[str, Dict[str, Any]],
                       by_type: Dict[str, str]) -> bool:
    """Whether an object is one document of the root rather than instances by type (I71).

    It is a document when it has a key the root declares, as a value or a nested object, and a
    key the root declares that holds what the root says it holds (a value, or an object where
    the root has a link) is not read as a type, though a definition has its name. An object
    whose keys are all types holding lists, and none of them the root's, is instances by type."""
    declared = set(root["properties"]) | set(root["links"])
    own = [key for key in instances if key in declared]
    if not own:
        return False
    def as_type(key: str) -> bool:
        return (key in layout or key in by_type) and isinstance(instances[key], list) and key not in root["properties"] \
            and not (key in root["links"] and root["links"][key][2])
    return not all(as_type(key) for key in instances)


def _document_root(document: Dict[str, Any], layout: Dict[str, Dict[str, Any]], root_name: str = "records",
                   root_key: Optional[str] = None) -> Optional[str]:
    """The definition a whole document is an instance of: the schema's root object, or the
    definition its root names with `$ref` (`{"$ref": "#/definitions/config"}`)."""
    key = root_key or str(document.get("title") or root_name)
    if _is_object_schema(document) and key in layout:
        return key
    name = _ref_name(document.get("$ref"))
    if name is not None and name in layout:
        return name
    return None


def jsonschema_instances_to_records(document: Dict[str, Any], instances: Any, *, id_prefix: str = "",
                                    package_id: str = "records") -> Dict[str, Any]:
    """`package_id` names the root object of a schema with no `title`, as the import of the
    same schema into that package did (I76), so its records land on the installed root type."""
    if not ID_PREFIX_PATTERN.match(id_prefix or ""):
        raise InterchangeError("id_prefix may hold up to 64 letters, digits, '_', '.', ':' or '-'")
    layout: Dict[str, Dict[str, Any]] = {}
    jsonschema_to_manifest(document, package_id=package_id, layout=layout)
    root_key = _root_key(document, package_id)
    document = _flatten_all_of(document, _definitions(document))  # its root as the manifest read it (I72)
    by_type = {entry["type_id"]: name for name, entry in layout.items()}
    if isinstance(instances, list):
        root = root_key if _is_object_schema(document) or _list_root(document) is not None \
            else _list_root_ref(document)
        if root is None or root not in layout:
            raise InterchangeError("A list of instances needs a schema whose root is an object; otherwise send {type: [instances]}")
        batches = [(root, instances)]
    elif isinstance(instances, dict) and _document_root(document, layout, package_id, root_key) and _reads_as_document(
            instances, layout[str(_document_root(document, layout, package_id, root_key))], layout, by_type):
        # One document of the schema itself, as a configuration file is (SchemaStore's 1,702
        # test files are each one): its root object is the one instance (I71). It is taken for
        # one when it has a key the root declares; an object whose every key names a type and
        # holds a list, or that names no root property, is read as instances by type as before.
        batches = [(str(_document_root(document, layout, package_id, root_key)), [instances])]
    elif isinstance(instances, dict):
        batches = []
        for key, rows in instances.items():
            name = key if key in layout else by_type.get(key)
            if name is None:
                raise InterchangeError(f"{key!r} is not an object type of this schema")
            if not isinstance(rows, list):
                raise InterchangeError(f"The instances of {key!r} must be a list")
            batches.append((name, rows))
    else:
        raise InterchangeError("Instances must be a list, or an object of lists by type")

    records: Dict[str, List[Dict[str, Any]]] = {}
    seen: Dict[Tuple[str, str], Dict[str, Any]] = {}
    links: Dict[str, List[Dict[str, Any]]] = {}
    link_seen: set = set()
    notes: List[Dict[str, str]] = []
    generated: set = set()
    key_only = 0
    count = 0

    def note(code: str, subject: str, message: str) -> None:
        if len(notes) < 200:
            notes.append({"code": code, "subject": subject, "message": message})

    def walk(name: str, value: Dict[str, Any], depth: int) -> str:
        nonlocal key_only, count
        if depth > MAX_DEPTH:
            raise InterchangeError("Instances are nested too deeply")
        entry = layout[name]
        type_id = entry["type_id"]
        key_name = entry["primary_key"]
        raw_key = next((raw for raw, prop in entry["properties"].items() if prop == key_name), None)
        key_value = value.get(raw_key) if raw_key is not None else None
        record: Dict[str, Any] = {}
        if key_value is None or isinstance(key_value, (dict, list, bool)):
            # No key in the data: a stable id from the content, so converting the same data
            # twice gives the same ids and a re-run updates rather than duplicates.
            canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
            object_id = f"{id_prefix}{type_id}-{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:16]}"
            generated.add(object_id)
            if key_name == "id" and raw_key is None:
                record["id"] = object_id
        else:
            object_id = f"{id_prefix}{key_value}"
        record["_object_id"] = object_id
        for raw, item in value.items():
            if raw in entry["properties"]:
                record[entry["properties"][raw]] = item
            elif raw in entry["links"]:
                link_id, target, many = entry["links"][raw]
                targets = item if many and isinstance(item, list) else [item]
                for target_value in targets:
                    if isinstance(target_value, dict):
                        target_id = walk(target, target_value, depth + 1)
                    elif isinstance(target_value, (str, int)) and not isinstance(target_value, bool):
                        target_id = f"{id_prefix}{target_value}"
                        key_only += 1
                    else:
                        continue
                    if (link_id, object_id, target_id) not in link_seen:
                        link_seen.add((link_id, object_id, target_id))
                        links.setdefault(link_id, []).append({"source_id": object_id, "target_id": target_id})
            else:
                note("UNKNOWN_FIELD", f"{name}.{raw}", "The schema does not declare this field; left out")
        previous = seen.get((type_id, object_id))
        if previous is None:
            count += 1
            if count > MAX_RECORDS:
                raise InterchangeError(f"More than {MAX_RECORDS} records; split the data")
            seen[(type_id, object_id)] = record
            records.setdefault(type_id, []).append(record)
        elif previous != record:
            note("DUPLICATE_DIFFERS", object_id, f"{type_id} {object_id} appears more than once with different values; the first is kept")
        return object_id

    for name, rows in batches:
        for row in rows:
            if not isinstance(row, dict):
                raise InterchangeError(f"Each instance of {name!r} must be a JSON object")
            walk(name, row, 0)
    if generated:
        note("GENERATED_IDS", "", f"{len(generated)} object(s) had no key value; each was given a stable id from its content")
    if key_only:
        note("LINK_BY_KEY", "", f"{key_only} link row(s) name their target by key alone; that object must exist before the links are made")
    for rows in links.values():
        rows.sort(key=lambda row: (row["source_id"], row["target_id"]))
    return {"records": records, "counts": {name: len(rows) for name, rows in records.items()},
            "links": links, "link_counts": {name: len(rows) for name, rows in links.items()}, "notes": notes}


REFERENCE_ROW_LIMIT = 10_000


_SKOS_LINKS = {"broader", "narrower", "inScheme", "topConceptOf", "hasTopConcept"}


def individuals_as_reference_data(triples: List[Triple], result: ImportResult) -> ImportResult:
    """Carry a model file's typed individuals into the manifest as reference data (I27).

    For a code list published in OWL (currencies, exchanges), the individuals are the point.
    Each individual of a class that became an object type becomes a row of that type, keyed by
    the type's primary key, with the values of the type's own properties. What has no place in
    a row (an individual of a class not imported, a value of an undeclared property, a link
    between individuals) is reported, not guessed at. A file this platform wrote already
    carries its reference data, so it is left as it is."""
    manifest = result.manifest
    if manifest.get("reference_data"):
        return result
    several_values: set = set()
    records = triples_to_records(triples, manifest=manifest, class_ids=result.class_ids, as_objects=False,
                                 several_out=several_values)
    types = {item["id"]: item for item in manifest.get("object_types") or []}
    notes = [note for note in result.report.get("notes") or [] if note.get("code") != "INDIVIDUALS_SKIPPED"]
    blocks: List[Dict[str, Any]] = []
    total = 0
    skos = result.skos or {}
    for class_name, rows in sorted(records["records"].items()):
        if skos and class_name in ("Concept", "ConceptScheme") and class_name not in types:
            continue  # read below, scheme by scheme (I34)
        item = types.get(class_name)
        key = (item or {}).get("primary_key")
        if not item or not key:
            notes.append({"code": "INDIVIDUALS_NOT_CARRIED", "subject": class_name,
                          "message": f"{len(rows)} individual(s) of a class that is not an object type with a key; load them as records"})
            continue
        declared = set(item.get("properties") or {})
        kept, seen, dropped = [], set(), set()
        several: Dict[str, List[str]] = {}
        for row in rows:
            values = {name: value for name, value in row.items() if name in declared}
            dropped.update(name for name in row if name not in declared and not name.startswith("_") and name != "id")
            for name, value in list(values.items()):
                spec = item["properties"].get(name) or {}
                if (class_name, row.get("id"), name) in several_values and property_base_type(spec) != "array" and name != key:
                    # A property that holds one value, given several (FIBO gives a currency two
                    # numeric codes): the first in order is kept and the rest reported (I58).
                    if not value:
                        values.pop(name)
                        continue
                    values[name] = sorted(value, key=str)[0]
                    if len(value) > 1:
                        several.setdefault(name, []).append(str(row.get("id")))
            if values.get(key) in (None, "") or str(values[key]) in seen:
                continue
            seen.add(str(values[key]))
            kept.append(values)
        for name, holders in sorted(several.items()):
            notes.append({"code": "SEVERAL_VALUES", "subject": class_name,
                          "message": f"{len(holders)} individual(s) ({', '.join(holders[:5])}) give several values of {name}, "
                                     "which holds one; the first in order was kept"})
        if dropped:
            notes.append({"code": "VALUES_NOT_CARRIED", "subject": class_name,
                          "message": f"values of {', '.join(sorted(dropped))}, which {class_name} does not declare, were left out"})
        if kept:
            blocks.append({"object_type_id": class_name, "rows": kept})
            total += len(kept)
    if skos:
        graph = _Graph(triples)
        for type_id, (_, concepts) in sorted(skos.items()):
            kept, seen = [], set()
            for row in _skos_rows(graph, concepts):
                if row["id"] in seen:
                    notes.append({"code": "DUPLICATE_DIFFERS", "subject": type_id,
                                  "message": f"two concepts share the local name {row['id']}; the first was kept"})
                    continue
                seen.add(row["id"])
                kept.append(row)
            blocks.append({"object_type_id": type_id, "rows": kept})
            total += len(kept)
    # Links come keyed by the property's local name; SKOS's own are carried in the rows.
    links = [name for name in records.get("links") or {} if not (skos and name in _SKOS_LINKS)]
    if links:
        notes.append({"code": "INDIVIDUAL_LINKS_NOT_CARRIED", "subject": "",
                      "message": "references between individuals are not reference data; load them with rdf-records after installing"})
    if total > REFERENCE_ROW_LIMIT:
        notes.append({"code": "TOO_MANY_INDIVIDUALS", "subject": "",
                      "message": f"{total} individuals; a package carries at most {REFERENCE_ROW_LIMIT}. Load them with rdf-records instead"})
        blocks = []
    if blocks:
        manifest["reference_data"] = blocks
    result.report["notes"] = notes
    result.report["reference_rows"] = total if blocks else 0
    return result


MAX_FILES = 500  # FIBO in full is a few hundred modules
MAX_SET_BYTES = 4 * MAX_INPUT_BYTES


_EXPANSION_BUDGET: "contextvars.ContextVar[Optional[List[int]]]" = contextvars.ContextVar("expansion_budget", default=None)


def parse_files(files: List[Tuple[str, str]]) -> List[Triple]:
    """Several RDF files as one graph (I50): each file's blank nodes kept apart from the other
    files', and a statement two files share counted once."""
    if len(files) > MAX_FILES:
        raise InterchangeError(f"At most {MAX_FILES} files are read together")
    if sum(len(text.encode("utf-8")) for text, _ in files) > MAX_SET_BYTES:
        raise InterchangeError(f"The files together are larger than {MAX_SET_BYTES} bytes")
    merged: Dict[Triple, None] = {}
    token = _EXPANSION_BUDGET.set([MAX_EXPANDED_BYTES])
    try:
        for index, (text, fmt) in enumerate(files):
            def scoped(term: Term) -> Term:
                return BNode(f"f{index}.{term.label}") if isinstance(term, BNode) else term
            try:
                for subject, predicate, obj in parse(text, fmt):
                    merged.setdefault((scoped(subject), predicate, scoped(obj)), None)
            except InterchangeError as exc:
                raise InterchangeError(f"File {index + 1}: {exc}") from None
    finally:
        _EXPANSION_BUDGET.reset(token)
    return list(merged)


def import_texts(files: List[Tuple[str, str]], *, package_id: str, individuals: bool = False) -> ImportResult:
    """Several files read as one model (I50): a modular ontology such as FIBO, whose modules
    owl:import one another, arrives whole, with each owl:imports of a file in the set followed.

    Each file is parsed alone, its blank nodes kept apart from the other files', and a statement
    two files share is counted once. JSON Schema is imported one file at a time.
    """
    if not files:
        raise InterchangeError("No file was given")
    if len(files) > MAX_FILES:
        raise InterchangeError(f"At most {MAX_FILES} files are imported together")
    if sum(len(text.encode("utf-8")) for text, _ in files) > MAX_SET_BYTES:
        raise InterchangeError(f"The files together are larger than {MAX_SET_BYTES} bytes")
    if len(files) == 1:
        return import_text(files[0][0], files[0][1], package_id=package_id, individuals=individuals)
    if any(fmt == "jsonschema" for _, fmt in files):
        raise InterchangeError("JSON Schema files are imported one at a time")
    triples = parse_files(files)
    result = triples_to_manifest(triples, package_id=package_id)
    result.report["files"] = len(files)
    return individuals_as_reference_data(triples, result) if individuals else result


def import_text(text: str, fmt: str, *, package_id: str, individuals: bool = False) -> ImportResult:
    if fmt == "jsonschema":
        if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
            raise InterchangeError("Input is larger than 5 MB")
        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InterchangeError(f"Not JSON: {exc.msg} on line {exc.lineno}") from exc
        return jsonschema_to_manifest(document, package_id=package_id)
    triples = parse(text, fmt)
    result = triples_to_manifest(triples, package_id=package_id)
    return individuals_as_reference_data(triples, result) if individuals else result

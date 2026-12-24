"""What changed between two package versions, and whether it breaks (I23).

PLAN_MIDTERM_2026-12-24 P2. A change is *breaking* when something that worked against the
older version can stop working against the newer one: a stored object that was valid can
become invalid, a write that was accepted can be refused, or a caller that named a type,
property, link or action can find it gone. Everything else is additive or cosmetic.

The classification follows semantic versioning (semver.org 2.0.0): a breaking change needs a
new major version, except below 1.0.0, where anything may change.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from . import ontology_interchange

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

# How strict each cardinality is on each end: (sources per target at most one, targets per source at most one).
_CARDINALITY = {"MANY_TO_MANY": (False, False), "ONE_TO_MANY": (True, False),
                "MANY_TO_ONE": (False, True), "ONE_TO_ONE": (True, True)}


def parse_version(version: str) -> Optional[Tuple[int, int, int]]:
    match = SEMVER.match(str(version or ""))
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def _by_id(items: Any) -> Dict[str, Dict[str, Any]]:
    return {str(item.get("id")): item for item in items or [] if isinstance(item, dict) and item.get("id")}


def _properties(item: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The schema a type enforces: a profile's properties where the manifest carries them,
    as install does (I16), else the type's own."""
    profile = item.get("profile") if isinstance(item.get("profile"), dict) else {}
    raw = profile.get("properties") if isinstance(profile.get("properties"), dict) and profile.get("properties") else item.get("properties")
    return {name: spec for name, spec in (raw or {}).items() if not str(name).startswith("__") and isinstance(spec, dict)}


def _required(spec: Dict[str, Any]) -> bool:
    return bool(spec.get("required"))


def _bound(spec: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if spec.get(key) is not None:
            return spec[key]
    return None


def _rule_changes(type_id: str, name: str, old: Dict[str, Any], new: Dict[str, Any]) -> List[Dict[str, Any]]:
    changes: List[Dict[str, Any]] = []
    path = f"object_types.{type_id}.properties.{name}"

    def change(kind: str, breaking: bool, detail: str) -> None:
        changes.append({"kind": kind, "path": path, "breaking": breaking, "detail": detail})

    old_type, new_type = ontology_interchange.property_base_type(old), ontology_interchange.property_base_type(new)
    if old_type != new_type:
        change("property_type_changed", True, f"base type {old_type} -> {new_type}")
        return changes
    if _required(old) != _required(new):
        change("property_required_changed", _required(new), "now required" if _required(new) else "no longer required")
    for keys, label, tighter in ((("minimum",), "minimum", lambda a, b: b > a), (("maximum",), "maximum", lambda a, b: b < a),
                                 (("exclusive_minimum",), "exclusive_minimum", lambda a, b: b > a),
                                 (("exclusive_maximum",), "exclusive_maximum", lambda a, b: b < a),
                                 (("min_length", "minLength"), "min_length", lambda a, b: b > a),
                                 (("max_length", "maxLength"), "max_length", lambda a, b: b < a)):
        before, after = _bound(old, *keys), _bound(new, *keys)
        if before == after:
            continue
        if after is None:
            change("rule_removed", False, f"{label} {before} removed")
        elif before is None:
            change("rule_added", True, f"{label} {after} added")
        else:
            change("rule_changed", bool(tighter(before, after)), f"{label} {before} -> {after}")
    if old.get("pattern") != new.get("pattern"):
        if not new.get("pattern"):
            change("rule_removed", False, "pattern removed")
        else:
            # Whether one regular expression accepts everything another does is not decidable
            # in general, so a changed pattern counts as breaking.
            change("rule_added" if not old.get("pattern") else "rule_changed", True, f"pattern {old.get('pattern')!r} -> {new.get('pattern')!r}")
    elif new.get("pattern") and (old.get("pattern_flags") or "") != (new.get("pattern_flags") or ""):
        # Flags change what the same pattern matches (I28); a flag only ever added loosens it.
        removed = set(old.get("pattern_flags") or "") - set(new.get("pattern_flags") or "")
        added_q = "q" in set(new.get("pattern_flags") or "") - set(old.get("pattern_flags") or "")
        change("rule_changed", bool(removed) or added_q,
               f"pattern flags {old.get('pattern_flags') or ''!r} -> {new.get('pattern_flags') or ''!r}")
    for key in ("less_than", "less_than_or_equals", "equals", "disjoint"):
        # A rule against another property (I33): any new or changed one can refuse a stored object.
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if not after:
            change("rule_removed", False, f"{key} {before} removed")
        else:
            change("rule_added" if not before else "rule_changed", True, f"{key} {before} -> {after}" if before else f"{key} {after} added")
    if bool(old.get("unique")) != bool(new.get("unique")):
        # A value two objects already share refuses the next write of either (I38).
        change("rule_added" if new.get("unique") else "rule_removed", bool(new.get("unique")),
               "now unique" if new.get("unique") else "no longer unique")
    old_enum, new_enum = old.get("enum"), new.get("enum")
    if old_enum != new_enum:
        if not isinstance(new_enum, list):
            change("rule_removed", False, "enum removed")
        elif not isinstance(old_enum, list):
            change("rule_added", True, f"enum {new_enum} added")
        else:
            removed = [value for value in old_enum if value not in new_enum]
            added = [value for value in new_enum if value not in old_enum]
            change("enum_changed", bool(removed), f"removed {removed}, added {added}")
    return changes


def _reference_rows(manifest: Dict[str, Any]) -> Dict[tuple, Any]:
    keys = {}
    for item in manifest.get("object_types") or []:
        if isinstance(item, dict):
            profile = item.get("profile") if isinstance(item.get("profile"), dict) else {}
            keys[str(item.get("id"))] = item.get("primary_key") or profile.get("primary_key")
    rows: Dict[tuple, Any] = {}
    for block in manifest.get("reference_data") or []:
        if not isinstance(block, dict):
            continue
        type_id = str(block.get("object_type_id"))
        key = keys.get(type_id)
        for row in block.get("rows") or []:
            if isinstance(row, dict) and key and row.get(key) not in (None, ""):
                rows[(type_id, str(row[key]))] = row
    return rows


def diff_manifests(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    changes: List[Dict[str, Any]] = []

    def add(kind: str, path: str, breaking: bool, detail: str = "") -> None:
        changes.append({"kind": kind, "path": path, "breaking": breaking, "detail": detail})

    old_types, new_types = _by_id(old.get("object_types")), _by_id(new.get("object_types"))
    for type_id in sorted(set(old_types) - set(new_types)):
        add("object_type_removed", f"object_types.{type_id}", True)
    for type_id in sorted(set(new_types) - set(old_types)):
        add("object_type_added", f"object_types.{type_id}", False)
    for type_id in sorted(set(old_types) & set(new_types)):
        before, after = old_types[type_id], new_types[type_id]
        old_props, new_props = _properties(before), _properties(after)
        for name in sorted(set(old_props) - set(new_props)):
            add("property_removed", f"object_types.{type_id}.properties.{name}", True)
        for name in sorted(set(new_props) - set(old_props)):
            add("property_added", f"object_types.{type_id}.properties.{name}", _required(new_props[name]),
                "required, so stored objects and writes without it fail" if _required(new_props[name]) else "optional")
        for name in sorted(set(old_props) & set(new_props)):
            changes.extend(_rule_changes(type_id, name, old_props[name], new_props[name]))
        if (before.get("primary_key") or None) != (after.get("primary_key") or None):
            add("primary_key_changed", f"object_types.{type_id}.primary_key", True,
                f"{before.get('primary_key')} -> {after.get('primary_key')}")
        for key in ("display_name", "description", "title_key"):
            if before.get(key) != after.get(key):
                add(f"{key}_changed", f"object_types.{type_id}.{key}", False)
        # The parents a type names (I52) change no stored object, since `properties` is already
        # the full, inherited list; a reader of the hierarchy still wants to know.
        if (before.get("parents") or []) != (after.get("parents") or []):
            add("parents_changed", f"object_types.{type_id}.parents", False,
                f"{before.get('parents') or []} -> {after.get('parents') or []}")

    old_links, new_links = _by_id(old.get("link_types")), _by_id(new.get("link_types"))
    for link_id in sorted(set(old_links) - set(new_links)):
        add("link_type_removed", f"link_types.{link_id}", True)
    for link_id in sorted(set(new_links) - set(old_links)):
        add("link_type_added", f"link_types.{link_id}", False)
    for link_id in sorted(set(old_links) & set(new_links)):
        before, after = old_links[link_id], new_links[link_id]
        for end in ("source_object_type_id", "target_object_type_id"):
            if before.get(end) != after.get(end):
                add("link_end_changed", f"link_types.{link_id}.{end}", True, f"{before.get(end)} -> {after.get(end)}")
        old_rule = _CARDINALITY.get(str(before.get("cardinality") or "MANY_TO_MANY").upper(), (False, False))
        new_rule = _CARDINALITY.get(str(after.get("cardinality") or "MANY_TO_MANY").upper(), (False, False))
        if old_rule != new_rule:
            tighter = any(now and not then for then, now in zip(old_rule, new_rule))
            add("cardinality_changed", f"link_types.{link_id}.cardinality", tighter,
                f"{before.get('cardinality')} -> {after.get('cardinality')}")
        for key in ("display_name", "description"):
            if before.get(key) != after.get(key):
                add(f"{key}_changed", f"link_types.{link_id}.{key}", False)

    old_actions, new_actions = _by_id(old.get("action_types")), _by_id(new.get("action_types"))
    for action_id in sorted(set(old_actions) - set(new_actions)):
        add("action_type_removed", f"action_types.{action_id}", True)
    for action_id in sorted(set(new_actions) - set(old_actions)):
        add("action_type_added", f"action_types.{action_id}", False)
    for action_id in sorted(set(old_actions) & set(new_actions)):
        before, after = old_actions[action_id], new_actions[action_id]
        old_params = before.get("parameters") if isinstance(before.get("parameters"), dict) else {}
        new_params = after.get("parameters") if isinstance(after.get("parameters"), dict) else {}
        for name in sorted(set(old_params) - set(new_params)):
            add("parameter_removed", f"action_types.{action_id}.parameters.{name}", True)
        for name in sorted(set(new_params) - set(old_params)):
            required = isinstance(new_params[name], dict) and bool(new_params[name].get("required"))
            add("parameter_added", f"action_types.{action_id}.parameters.{name}", required, "required" if required else "optional")
        if before.get("rules") != after.get("rules"):
            # What an action writes changed; callers still call it the same way.
            add("action_rules_changed", f"action_types.{action_id}.rules", False, "what the action changes is different")

    old_deps = {str(item.get("package_id")): str(item.get("version")) for item in old.get("dependencies") or [] if isinstance(item, dict)}
    new_deps = {str(item.get("package_id")): str(item.get("version")) for item in new.get("dependencies") or [] if isinstance(item, dict)}
    for package_id in sorted(set(old_deps) | set(new_deps)):
        if old_deps.get(package_id) != new_deps.get(package_id):
            # A new or different dependency must be installed first, which an installer may not have.
            add("dependency_changed", f"dependencies.{package_id}", package_id in new_deps,
                f"{old_deps.get(package_id)} -> {new_deps.get(package_id)}")

    # Reference data (I24): a row the new version drops is retired on upgrade, so anything that
    # names it loses it; a new or changed row is data, not a change of rules.
    old_rows, new_rows = _reference_rows(old), _reference_rows(new)
    for type_id, key in sorted(set(old_rows) | set(new_rows)):
        path = f"reference_data.{type_id}.{key}"
        if (type_id, key) not in new_rows:
            add("reference_row_removed", path, True)
        elif (type_id, key) not in old_rows:
            add("reference_row_added", path, False)
        elif old_rows[(type_id, key)] != new_rows[(type_id, key)]:
            add("reference_row_changed", path, False)

    breaking = [change for change in changes if change["breaking"]]
    return {"changes": changes, "breaking": bool(breaking),
            "summary": {"changes": len(changes), "breaking": len(breaking)}}


def required_bump(old_version: str, new_version: str, breaking: bool) -> Optional[str]:
    """Why `new_version` is the wrong number for a change, or None. Only a breaking change on
    the same major version at or above 1.0.0 is wrong; versions that are not semver are
    not judged."""
    old, new = parse_version(old_version), parse_version(new_version)
    if old is None or new is None or not breaking:
        return None
    if new[0] == old[0] and new[0] >= 1:
        return f"{new_version} keeps major version {new[0]} of {old_version}, but the change breaks; publish it as {new[0] + 1}.0.0"
    return None

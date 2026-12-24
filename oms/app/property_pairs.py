"""Rules between two properties of the same object (I33).

SHACL's property pair constraints compare a property's values with another property's on the
same focus node: sh:lessThan, sh:lessThanOrEquals, sh:equals and sh:disjoint. A property spec
here names the other property under `less_than`, `less_than_or_equals`, `equals` or `disjoint`,
so "a lease ends after it starts" is `start_date: {"less_than": "end_date"}`.

The meanings are SHACL's. A list is the property's set of values. `less_than` fails for each
pair of values that is not less, a pair that cannot be compared included. `equals` fails when
the two sets differ and `disjoint` when they share a value. A rule is checked only when both
properties hold a value, as SHACL's are: whether a property must have one is `required`.

Numbers compare as numbers; text that both sides write as an ISO 8601 date or date-time
compares as that point in time; other text compares as text.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

# The spec key, SHACL's constraint component, and the words a failure uses.
PAIR_RULES: Dict[str, Tuple[str, str]] = {
    "less_than": ("LessThanConstraintComponent", "is not less than"),
    "less_than_or_equals": ("LessThanOrEqualsConstraintComponent", "is greater than"),
    "equals": ("EqualsConstraintComponent", "does not equal"),
    "disjoint": ("DisjointConstraintComponent", "shares a value with"),
}
PAIR_KEYS = tuple(PAIR_RULES)


def _values(value: Any) -> List[Any]:
    if value is None:
        return []
    return [item for item in value if item is not None] if isinstance(value, list) else [value]


def _instant(text: str) -> Optional[Any]:
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return moment
    except ValueError:
        return None


def _comparable(left: Any, right: Any) -> Optional[Tuple[Any, Any]]:
    """The two values in a form that orders them, or None when they cannot be ordered."""
    if isinstance(left, bool) or isinstance(right, bool):
        return None
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left, right
    if isinstance(left, str) and isinstance(right, str):
        a, b = _instant(left), _instant(right)
        if a is not None and b is not None:
            if type(a) is not type(b):
                return None
            if isinstance(a, datetime) and (a.tzinfo is None) != (b.tzinfo is None):
                return None
            return a, b
        if a is None and b is None:
            return left, right
    return None


def _key(value: Any) -> Any:
    """A value as a set member, with its kind, since Python takes True for 1 and 1.0 for 1."""
    kind = "boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else type(value).__name__
    try:
        hash(value)
        return kind, value
    except TypeError:
        return kind, repr(value)


def failures(name: str, rule: str, values: Any, others: Any, other: str) -> List[str]:
    """Each way `name`'s values break `rule` against `other`'s, as messages."""
    mine, theirs = _values(values), _values(others)
    if not mine or not theirs:
        return []
    words = PAIR_RULES[rule][1]
    if rule == "equals":
        if {_key(item) for item in mine} != {_key(item) for item in theirs}:
            return [f"Property '{name}' {words} '{other}'"]
        return []
    if rule == "disjoint":
        if {_key(item) for item in mine} & {_key(item) for item in theirs}:
            return [f"Property '{name}' {words} '{other}'"]
        return []
    broken: List[str] = []
    for left in mine:
        for right in theirs:
            pair = _comparable(left, right)
            if pair is None:
                broken.append(f"Property '{name}' cannot be compared with '{other}'")
            elif (rule == "less_than" and not pair[0] < pair[1]) or (rule == "less_than_or_equals" and pair[0] > pair[1]):
                broken.append(f"Property '{name}' {words} '{other}'")
            if broken:
                return broken
    return broken


def declared(schema: Dict[str, Any]) -> Iterable[Tuple[str, str, str]]:
    """(property, rule, other property) for each pair rule an active property declares."""
    for name, spec in (schema or {}).items():
        if not isinstance(spec, dict) or str(spec.get("status", "active")).lower() != "active":
            continue
        for rule in PAIR_KEYS:
            other = spec.get(rule)
            if isinstance(other, str) and other:
                yield name, rule, other


def object_failures(schema: Dict[str, Any], properties: Dict[str, Any]) -> List[Tuple[str, str, str]]:
    """(property, constraint component, message) for each pair rule the object breaks."""
    broken: List[Tuple[str, str, str]] = []
    for name, rule, other in declared(schema):
        for message in failures(name, rule, (properties or {}).get(name), (properties or {}).get(other), other):
            broken.append((name, PAIR_RULES[rule][0], message))
    return broken


_KINDS = {"integer": "number", "long": "number", "short": "number", "byte": "number", "float": "number",
          "double": "number", "decimal": "number", "number": "number", "date": "date", "timestamp": "instant",
          "datetime": "instant", "string": "text", "array": "list"}


def _kind(spec: Any) -> Optional[str]:
    if not isinstance(spec, dict):
        return None
    return _KINDS.get(str(spec.get("base_type") or spec.get("type") or "string"))


def ordering_error(name: str, rule: str, spec: Any, other: str, other_spec: Any) -> Optional[str]:
    """Why `name` cannot be ordered against `other`, or None. A list's values could be anything,
    so a list is let through; two kinds that never compare would refuse every object that holds both."""
    if rule not in ("less_than", "less_than_or_equals"):
        return None
    mine, theirs = _kind(spec), _kind(other_spec)
    if "list" in (mine, theirs):
        return None
    if mine is None or theirs is None or mine != theirs:
        return (f"Property '{name}' {rule} names '{other}', and a {spec.get('base_type') if isinstance(spec, dict) else spec} "
                f"cannot be ordered against a {other_spec.get('base_type') if isinstance(other_spec, dict) else other_spec}")
    return None


def declaration_errors(name: str, spec: Dict[str, Any], properties: Dict[str, Any]) -> List[str]:
    """What is wrong with the pair rules `spec` declares, given the type's properties by name."""
    errors: List[str] = []
    for rule in PAIR_KEYS:
        other = spec.get(rule)
        if other is None:
            continue
        if not isinstance(other, str) or not other:
            errors.append(f"Property '{name}' {rule} must name a property")
        elif other == name:
            errors.append(f"Property '{name}' {rule} cannot name the property itself")
        elif other not in properties:
            errors.append(f"Property '{name}' {rule} names '{other}', which the type does not have")
        else:
            problem = ordering_error(name, rule, spec, other, properties[other])
            if problem:
                errors.append(problem)
    return errors

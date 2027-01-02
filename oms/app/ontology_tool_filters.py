"""Filters for the ontology tools: equality, ranges, substrings and lists (N5 of PLAN_EVALS_ROUND_2026-12-28).

A filter maps a property name to either a plain value (equality, the form the tools always took)
or to an operator object:

  {"tier": "gold"}                         equality, as before
  {"amount": {"gte": 100, "lt": 500}}      every operator on a property must hold
  {"name": {"contains": "acme"}}           case-insensitive substring of a string
  {"status": {"in": ["open", "late"]}}     one of a list
  {"status": {"ne": "closed"}}

Operators are checked against the property's declared type before anything is read, so a model
gets a refusal it can read and correct (`ordered comparisons need a number or string property`)
instead of an empty result or an exception. A property with no declared type (or `any`, `json`)
takes any operator; a row whose value is of another kind than the operand simply does not match.

Values are compared by kind: numbers with numbers (an integer property accepts 5 or 5.0, never
"5" or true), strings with strings (as text, so ISO dates order correctly), booleans only for
equality and lists. Null is only for `eq`/`ne` (absent or null).
"""
from __future__ import annotations

import ast
import re
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

OPERATORS = ("eq", "ne", "lt", "lte", "gt", "gte", "contains", "in")
ORDERED = frozenset({"lt", "lte", "gt", "gte"})
PREDICATES_MAX = 20
IN_VALUES_MAX = 100
CONTAINS_CHARS_MAX = 200

NUMERIC_TYPES = frozenset({"integer", "number"})
UNTYPED = frozenset({None, "any", "json", "object", "geojson", "geometry"})

_SCALAR = {"type": ["string", "number", "integer", "boolean", "null"]}
_OPERATOR_OBJECT = {
    "type": "object",
    "description": "One or more operators, all of which must hold.",
    "properties": {
        "eq": {**_SCALAR, "description": "Equal to."},
        "ne": {**_SCALAR, "description": "Not equal to (a missing value counts as not equal)."},
        "lt": {"type": ["number", "string"], "description": "Less than (number, or string compared as text)."},
        "lte": {"type": ["number", "string"], "description": "Less than or equal to."},
        "gt": {"type": ["number", "string"], "description": "Greater than."},
        "gte": {"type": ["number", "string"], "description": "Greater than or equal to."},
        "contains": {"type": "string", "minLength": 1, "maxLength": CONTAINS_CHARS_MAX,
                     "description": "Case-insensitive substring of a string property, or an element of a list property."},
        "in": {"type": "array", "minItems": 1, "maxItems": IN_VALUES_MAX,
               "items": {"type": ["string", "number", "integer", "boolean"]}, "description": "Equal to one of these."},
    },
    "additionalProperties": False,
    "minProperties": 1,
}

FILTERS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "description": (
        "Property name to a value it must equal, or to an operator object: "
        '{"amount": {"gte": 100, "lt": 500}}, {"name": {"contains": "acme"}} (case-insensitive), '
        '{"status": {"in": ["open", "late"]}}, {"status": {"ne": "closed"}}. All conditions must hold. '
        "lt, lte, gt and gte need a number or string property (strings compare as text, so ISO dates "
        f"order correctly). At most {PREDICATES_MAX} conditions."
    ),
    "additionalProperties": {"anyOf": [_SCALAR, _OPERATOR_OBJECT]},
}


class FilterError(ValueError):
    """A filter the model can read and fix: an unknown operator or a value of the wrong type."""

    def __init__(self, message: str, field: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.field = field


@dataclass(frozen=True)
class Predicate:
    field: str
    op: str
    value: Any
    declared: Optional[str]


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if _number(value):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    return type(value).__name__


def _check_operand(field: str, op: str, value: Any, declared: Optional[str]) -> None:
    """Refuse an operand the property's declared type cannot be compared with."""
    where = f"filter on '{field}'"
    typed = declared not in UNTYPED
    if op == "in":
        if not isinstance(value, list) or not value:
            raise FilterError(f"{where}: 'in' needs a non-empty list", field)
        if len(value) > IN_VALUES_MAX:
            raise FilterError(f"{where}: 'in' takes at most {IN_VALUES_MAX} values", field)
        for item in value:
            if item is None or not _scalar(item):
                raise FilterError(f"{where}: 'in' takes strings, numbers or booleans", field)
            _check_operand(field, "eq", item, declared)
        return
    if op == "contains":
        if not isinstance(value, str) or not value:
            raise FilterError(f"{where}: 'contains' needs a non-empty string", field)
        if len(value) > CONTAINS_CHARS_MAX:
            raise FilterError(f"{where}: 'contains' takes at most {CONTAINS_CHARS_MAX} characters", field)
        if typed and declared not in {"string", "array"}:
            raise FilterError(f"{where}: 'contains' needs a string or list property; '{field}' is {declared}", field)
        return
    if op in ORDERED:
        if value is None or isinstance(value, bool) or not (_number(value) or isinstance(value, str)):
            raise FilterError(f"{where}: '{op}' needs a number or a string, got {_kind(value)}", field)
        if typed and declared not in NUMERIC_TYPES | {"string"}:
            raise FilterError(f"{where}: '{op}' needs a number or string property; '{field}' is {declared}", field)
    elif not _scalar(value):
        raise FilterError(f"{where}: '{op}' takes a string, number, boolean or null, got {_kind(value)}", field)
    if value is None:
        if op in ORDERED:
            raise FilterError(f"{where}: '{op}' cannot compare with null", field)
        return
    if not typed:
        return
    if declared in NUMERIC_TYPES and not _number(value):
        raise FilterError(f"{where}: '{field}' is {declared}; compare it with a number, not a {_kind(value)}", field)
    if declared == "string" and not isinstance(value, str):
        raise FilterError(f"{where}: '{field}' is a string; compare it with a string, not a {_kind(value)}", field)
    if declared == "boolean" and not isinstance(value, bool):
        raise FilterError(f"{where}: '{field}' is boolean; compare it with true or false", field)
    if declared == "array" and op in {"eq", "ne"}:
        raise FilterError(f"{where}: '{field}' is a list; use 'contains' to match an element", field)


_NAME_KEYS = ("name", "field", "property")


def _loaded(text: str) -> Any:
    """The value a filters string holds: JSON, JSON lacking at most three closing braces, or a
    Python literal (`ast.literal_eval`, which evaluates nothing but literals); None if none."""
    stripped = text.strip()
    for attempt in (stripped, stripped + "}", stripped + "}}", stripped + "}}}"):
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            continue
    if stripped.startswith("{") and len(stripped) <= 4000:
        # Python written for JSON, also lacking its last braces (llama3.2 3B, modules eval:
        # "{'shares': {'gt': 9000}").
        for attempt in (stripped, stripped + "}", stripped + "}}", stripped + "}}}"):
            try:
                return ast.literal_eval(attempt)
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                continue
    return None


_NUMBER_TEXT = re.compile(r"-?(?:\d+\.?\d*|\.\d+)")


def _as_declared(value: Any, declared: Optional[str]) -> Any:
    """A number written as a string ("4.387") read as the number, where the property is a number
    property; anything else unchanged. A model copies values out of text (modules eval: the 10-year
    yield compared as "4.387"), and the string cannot mean anything else there."""
    if declared not in NUMERIC_TYPES:
        return value
    if isinstance(value, list):
        return [_as_declared(item, declared) for item in value]
    if isinstance(value, str) and _NUMBER_TEXT.fullmatch(value.strip()):
        text = value.strip()
        return float(text) if any(mark in text for mark in ".") or declared not in {"integer", "int"} else int(text)
    return value


def normalize(filters: Any, schema: Dict[str, Any]) -> Tuple[Any, bool]:
    """`filters` in the documented shape, and whether it had to be rewritten. Small models write
    the same conditions in other shapes (E1 of PLAN_EVALS_ROUND_2026-12-28); each is read only
    where it cannot mean anything else:

      '{"tier": "gold"}'                          a JSON string of the object
      {"eq": {"tier": "gold"}}                    operator first, then property
      {"eq": {"name": "tier", "value": "gold"}}   operator first, property named by a key
      {"op": "gt", "prop": "revenue", "value": 100}   one condition spelled out
      "{'tier': 'gold'}"                          the object written as Python, not JSON
      '{"tier": {"eq": "gold"}'                   a JSON string lacking its last braces (at most 3)
      {"properties": {"tier": "gold"}}            wrapped as the object's properties
      {"in": [{"tier": "gold"}, {"tier": "silver"}]}   one property's values, each as an object

    The last three come from the file-data eval of PLAN_FILE_SOURCES_2027-01-01 (llama3.2 3B).

    An operator name is read as one only when the type has no property of that name. The caller
    checks the result against the mask, so a rewritten filter is refused on a masked property
    exactly as the documented shape is."""
    changed = False
    if isinstance(filters, str):
        loaded = _loaded(filters)
        if not isinstance(loaded, dict):
            return filters, False
        filters, changed = loaded, True
    if (isinstance(filters, dict) and set(filters) == {"properties"} and "properties" not in schema
            and isinstance(filters["properties"], dict) and filters["properties"]
            and not set(filters["properties"]) & set(OPERATORS)):
        # Only property names inside: {"properties": {"contains": ...}} is a filter on the whole
        # object and stays one (the mask refuses it).
        filters, changed = filters["properties"], True
    if not isinstance(filters, dict):
        return filters, changed
    # {"op": "gt", "prop": "revenue", "value": 100}: one condition spelled out as an object.
    op_key = next((key for key in ("op", "operator") if key in filters), None)
    name_key = next((key for key in _NAME_KEYS + ("prop",) if key in filters), None)
    if (op_key and name_key and set(filters) == {op_key, name_key, "value"} and not set(filters) & set(schema)
            and filters[op_key] in OPERATORS and isinstance(filters[name_key], str)):
        return {filters[name_key]: {filters[op_key]: filters["value"]}}, True
    out: Dict[str, Any] = {}

    def put(field: str, op: str, value: Any) -> None:
        current = out.get(field)
        if current is None and field not in out:
            out[field] = value if op == "eq" else {op: value}
            return
        merged = dict(current) if isinstance(current, dict) else {"eq": current}
        if op in merged:
            raise FilterError(f"filter on '{field}': '{op}' is given twice", field)
        merged[op] = value
        out[field] = merged

    for raw_key, condition in filters.items():
        key = str(raw_key)
        if (key == "in" and key not in schema and isinstance(condition, list) and condition
                and all(isinstance(item, dict) and len(item) == 1 for item in condition)
                and len({next(iter(item)) for item in condition}) == 1):
            # {"in": [{"kind": "support"}, {"kind": "resistance"}]}: one property, a value each
            # (qwen2.5 1.5B, file-data eval).
            changed = True
            put(str(next(iter(condition[0]))), "in", [next(iter(item.values())) for item in condition])
        elif key in OPERATORS and key not in schema and isinstance(condition, dict) and condition:
            changed = True
            named = next((name for name in _NAME_KEYS if name in condition), None)
            if named is not None and set(condition) == {named, "value"} and isinstance(condition[named], str):
                put(condition[named], key, condition["value"])
            else:
                for field, value in condition.items():
                    put(str(field), key, value)
        elif key not in out:
            out[key] = condition  # the documented shape, untouched: parse() judges it
        elif isinstance(condition, dict):
            for op, value in condition.items():
                put(key, str(op), value)
        else:
            put(key, "eq", condition)
    return out, changed


def parse(filters: Any, schema: Dict[str, Any], type_of) -> List[Predicate]:
    """Validated predicates for `filters`. `schema` is the type's property specs and `type_of`
    reads a spec's declared type (`runtime._schema_type`). Raises FilterError."""
    if filters is None:
        return []
    if not isinstance(filters, dict):
        raise FilterError("filters must be an object of property names to values or operator objects")
    predicates: List[Predicate] = []
    for raw_field, condition in filters.items():
        field = str(raw_field)
        if not field:
            raise FilterError("a filter needs a property name")
        declared = type_of(schema[field]) if field in schema else None
        if isinstance(condition, dict):
            if not condition:
                raise FilterError(f"filter on '{field}': the operator object is empty", field)
            unknown = sorted(str(key) for key in condition if key not in OPERATORS)
            if unknown:
                raise FilterError(f"filter on '{field}': unknown operator {', '.join(unknown)}; "
                                  f"use {', '.join(OPERATORS)}", field)
            pairs: List[Tuple[str, Any]] = [(op, condition[op]) for op in OPERATORS if op in condition]
        elif isinstance(condition, list) and declared not in UNTYPED and declared != "array":
            # A list of values for a property that holds one value can only mean any of them
            # (llama3.2 3B, file-data eval: {"kind": ["support", "resistance"]}).
            pairs = [("in", condition)]
        elif isinstance(condition, list):
            raise FilterError(f"filter on '{field}': a list needs an operator, as {{\"in\": [...]}}", field)
        else:
            pairs = [("eq", condition)]
        for op, value in pairs:
            if op != "contains":
                value = _as_declared(value, declared)
            _check_operand(field, op, value, declared)
            predicates.append(Predicate(field, op, value, declared))
    if len(predicates) > PREDICATES_MAX:
        raise FilterError(f"at most {PREDICATES_MAX} filter conditions")
    return predicates


def equality_part(predicates: List[Predicate]) -> Tuple[Dict[str, Any], List[Predicate]]:
    """The predicates SQL may push down (one plain equality per property) and the rest."""
    equal: Dict[str, Any] = {}
    rest: List[Predicate] = []
    for predicate in predicates:
        if predicate.op == "eq" and predicate.field not in equal:
            equal[predicate.field] = predicate.value
        else:
            rest.append(predicate)
    return equal, rest


def _equal(left: Any, right: Any) -> bool:
    # `True == 1` in Python: a boolean equals only a boolean.
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _holds(value: Any, op: str, operand: Any) -> bool:
    if op == "eq":
        return _equal(value, operand)
    if op == "ne":
        return not _equal(value, operand)
    if op == "in":
        return any(_equal(value, item) for item in operand)
    if op == "contains":
        needle = operand.casefold()
        if isinstance(value, str):
            return needle in value.casefold()
        if isinstance(value, list):
            return any(isinstance(item, str) and item.casefold() == needle for item in value)
        return False
    # Ordered: both numbers or both strings; anything else does not match.
    if _number(operand):
        if not _number(value):
            return False
    elif not isinstance(value, str):
        return False
    if op == "lt":
        return value < operand
    if op == "lte":
        return value <= operand
    if op == "gt":
        return value > operand
    return value >= operand


def matches(properties: Any, predicates: List[Predicate]) -> bool:
    props = properties if isinstance(properties, dict) else {}
    return all(_holds(props.get(predicate.field), predicate.op, predicate.value) for predicate in predicates)

"""
Data-confirmed ontology drafting: column profiles and link suggestions.

The Ontology Generator used to decide a property's type from the Python type of
its values and to look at one dataset at a time. Two consequences: every column
of a CSV upload became a ``string`` (CSV readers return text), and no
relationship between two datasets was ever proposed.

This module profiles values before anything is named, and proposes a link only
when the values on both sides actually match. It is deterministic and calls no
model, so it runs the same on a self-hosted install with no network.

The approach is adapted from NVIDIA Auto Ontology
(https://github.com/NVIDIA/auto-ontology, Apache-2.0): profile sampled values
(distinct ratio, keys, low-cardinality values, empty columns, date formats)
before drafting, and keep an inferred foreign key only when its values join.
No code was copied from that project; see docs/ONTOLOGY_PROFILING.md.
"""
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# A column is offered as an enum when it has few distinct values and they repeat.
ENUM_MAX_DISTINCT = 20
ENUM_MAX_RATIO = 0.5
ENUM_MIN_VALUES = 4
# Records profiled per dataset. Dataset rows are already in memory as JSON, so
# this only bounds the CPU spent on a very large asset.
PROFILE_ROW_LIMIT = 100_000
UNMATCHED_SAMPLE = 5

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})?$"
)
# (format, pattern). Day-first and month-first slashes are told apart below.
_DATE_PATTERNS: Sequence[Tuple[str, "re.Pattern[str]"]] = (
    ("%Y-%m-%d", re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")),
    ("%Y/%m/%d", re.compile(r"^(\d{4})/(\d{2})/(\d{2})$")),
    ("%d.%m.%Y", re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")),
)
_SLASH_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool))


def _key(value: Any) -> str:
    """A comparison key that treats 5, 5.0 and "5" as the same value.

    Values from a CSV upload are text and values from JSON are numbers, so a
    join between the two would otherwise never match.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        if _INT_RE.match(text) and not _has_leading_zero(text):
            return str(int(text))
        return text
    return json.dumps(value, sort_keys=True, default=str)


def _has_leading_zero(text: str) -> bool:
    digits = text.lstrip("+-")
    return len(digits) > 1 and digits.startswith("0")


def _month_day_ok(month: int, day: int) -> bool:
    return 1 <= month <= 12 and 1 <= day <= 31


def detect_date_format(values: Iterable[str]) -> Optional[str]:
    """The single strptime format every value fits, or None."""
    texts = [value.strip() for value in values]
    if not texts:
        return None
    for fmt, pattern in _DATE_PATTERNS:
        matches = [pattern.match(text) for text in texts]
        if not all(matches):
            continue
        ok = True
        for match in matches:
            parts = [int(part) for part in match.groups()]
            if fmt.startswith("%Y"):
                ok = _month_day_ok(parts[1], parts[2])
            else:
                ok = _month_day_ok(parts[1], parts[0])
            if not ok:
                break
        if ok:
            return fmt
    slash = [_SLASH_DATE_RE.match(text) for text in texts]
    if all(slash):
        firsts = [int(match.group(1)) for match in slash]
        seconds = [int(match.group(2)) for match in slash]
        if all(_month_day_ok(a, b) for a, b in zip(firsts, seconds)) and any(b > 12 for b in seconds):
            return "%m/%d/%Y"
        if all(_month_day_ok(b, a) for a, b in zip(firsts, seconds)) and any(a > 12 for a in firsts):
            return "%d/%m/%Y"
        # Every value fits both orders (e.g. 03/04/2026): the order cannot be read
        # from the data, so no format is claimed.
    return None


def suggest_text_type(values: Sequence[Any]) -> Tuple[Optional[str], Optional[str]]:
    """For a column whose values are all text, the base type the text holds.

    Returns (base_type, date_format). Leading zeros keep a column as text,
    because "00123" is an identifier and a number would lose the zeros.
    """
    texts = [value.strip() for value in values if isinstance(value, str) and value.strip()]
    if not texts or len(texts) != len([v for v in values if not _is_missing(v)]):
        return None, None
    lowered = {text.lower() for text in texts}
    if lowered <= {"true", "false"}:
        return "boolean", None
    if any(_has_leading_zero(text.split(".")[0]) for text in texts if _FLOAT_RE.match(text)):
        return None, None
    if all(_INT_RE.match(text) for text in texts):
        return ("long" if any(abs(int(text)) > 2**31 - 1 for text in texts) else "integer"), None
    if all(_FLOAT_RE.match(text) for text in texts):
        return "double", None
    date_format = detect_date_format(texts)
    if date_format:
        return "date", date_format
    if all(_TIMESTAMP_RE.match(text) for text in texts):
        return "timestamp", None
    return None, None


def profile_column(values: Sequence[Any]) -> Dict[str, Any]:
    """Counts and shape of one column, from its values in row order."""
    values = list(values[:PROFILE_ROW_LIMIT])
    present = [value for value in values if not _is_missing(value)]
    keys = [_key(value) for value in present]
    distinct = set(keys)
    total = len(values)
    non_null = len(present)
    distinct_ratio = round(len(distinct) / non_null, 4) if non_null else 0.0
    scalar = all(_is_scalar(value) and not isinstance(value, bool) for value in present)
    profile: Dict[str, Any] = {
        "rows": total,
        "non_null": non_null,
        "missing": total - non_null,
        "distinct": len(distinct),
        "distinct_ratio": distinct_ratio,
        "empty": total > 0 and non_null == 0,
        "candidate_key": bool(total) and non_null == total and len(distinct) == total and scalar,
        "enum_values": None,
        "suggested_base_type": None,
        "date_format": None,
    }
    if (
        non_null >= ENUM_MIN_VALUES
        and 1 < len(distinct) <= ENUM_MAX_DISTINCT
        and distinct_ratio <= ENUM_MAX_RATIO
        and all(_is_scalar(value) for value in present)
    ):
        first_seen: Dict[str, Any] = {}
        for value, key in zip(present, keys):
            first_seen.setdefault(key, value)
        profile["enum_values"] = [first_seen[key] for key in sorted(first_seen)]
    if present and all(isinstance(value, str) for value in present):
        base_type, date_format = suggest_text_type(present)
        profile["suggested_base_type"] = base_type
        profile["date_format"] = date_format
    return profile


def record_fields(records: Sequence[Dict[str, Any]], declared: Optional[Sequence[str]] = None) -> List[str]:
    names = [str(name) for name in declared or []]
    seen = set(names)
    for row in records[:PROFILE_ROW_LIMIT]:
        for key in (row or {}).keys():
            if key not in seen:
                seen.add(key)
                names.append(str(key))
    return names


# ---------------------------------------------------------------------------
# Link suggestions
# ---------------------------------------------------------------------------

_GENERIC_TOKENS = {"id", "key", "code", "ref", "fk", "no", "num", "number", "uuid", "pk"}
_DATASET_NOISE = {"raw", "dataset", "data", "table", "tbl", "dim", "fact", "staging", "stg", "clean", "v1", "v2", "export"}


def _tokens(name: str) -> List[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name or "")
    return [token for token in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if token]


def singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _entity_tokens(asset_id: str, display_name: Optional[str]) -> set:
    tokens = {singular(token) for token in _tokens(asset_id) + _tokens(display_name or "")}
    return tokens - _DATASET_NOISE - _GENERIC_TOKENS


def _name_affinity(source_field: str, target_field: str, target_entity: set) -> bool:
    if source_field.lower() == target_field.lower() and target_field.lower() not in _GENERIC_TOKENS:
        return True
    field_tokens = {singular(token) for token in _tokens(source_field)} - _GENERIC_TOKENS
    return bool(field_tokens & target_entity)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_") or "link"


_CONFIDENCE_RANK = {"high": 0, "medium": 1, "low": 2}


def suggest_links(
    assets: Sequence[Tuple[str, Optional[str], Sequence[Dict[str, Any]]]],
    *,
    min_containment: float = 0.95,
    include_weak: bool = False,
    limit: int = 200,
) -> Dict[str, Any]:
    """Links between datasets whose values actually match.

    ``assets`` is (asset_id, display_name, records) for each dataset. A link from
    ``source.field`` to ``target.key`` is proposed when ``key`` is a candidate key
    of the target (present and distinct in every row) and at least
    ``min_containment`` of the source field's distinct values are among the
    key's values, with at least one match.

    Confidence: ``high`` when every value matches and the names agree (``asset_id``
    to the ``assets`` dataset, or the same non-generic column name); ``medium``
    when the names agree, or every value matches and the values are not small
    integers that would match almost any numbered key; ``low`` otherwise, and only
    returned with ``include_weak``.
    """
    prepared = []
    for asset_id, display_name, records in assets:
        rows = [row or {} for row in list(records or [])[:PROFILE_ROW_LIMIT]]
        fields = record_fields(rows)
        columns = {field: [row.get(field) for row in rows] for field in fields}
        profiles = {field: profile_column(values) for field, values in columns.items()}
        prepared.append({
            "asset_id": asset_id,
            "display_name": display_name,
            "rows": len(rows),
            "columns": columns,
            "profiles": profiles,
            "entity": _entity_tokens(asset_id, display_name),
        })

    suggestions: List[Dict[str, Any]] = []
    for target in prepared:
        target_keys = {
            field: {_key(value) for value in target["columns"][field]}
            for field, profile in target["profiles"].items()
            if profile["candidate_key"]
        }
        if not target_keys:
            continue
        for source in prepared:
            for field, values in source["columns"].items():
                present = [value for value in values if not _is_missing(value)]
                if not present or any(isinstance(value, (bool, dict, list)) for value in present):
                    continue
                source_keys = [_key(value) for value in present]
                distinct = set(source_keys)
                for key_field, key_values in target_keys.items():
                    if source is target and field == key_field:
                        continue
                    matched = distinct & key_values
                    if not matched:
                        continue
                    containment = len(matched) / len(distinct)
                    if containment < min_containment:
                        continue
                    affinity = _name_affinity(field, key_field, target["entity"])
                    small_ints = all(_INT_RE.match(key) and abs(int(key)) <= max(len(key_values), 1000) for key in distinct)
                    if containment == 1.0 and affinity:
                        confidence = "high"
                    elif affinity or (containment == 1.0 and not small_ints and len(distinct) > 1):
                        confidence = "medium"
                    else:
                        confidence = "low"
                    if confidence == "low" and not include_weak:
                        continue
                    unmatched = sorted(distinct - key_values)[:UNMATCHED_SAMPLE]
                    suggestions.append({
                        "source_asset_id": source["asset_id"],
                        "source_field": field,
                        "target_asset_id": target["asset_id"],
                        "target_field": key_field,
                        "confidence": confidence,
                        "containment": round(containment, 4),
                        "matched_values": len(matched),
                        "source_distinct_values": len(distinct),
                        "rows_joined": sum(1 for key in source_keys if key in key_values),
                        "source_rows": source["rows"],
                        "unmatched_sample": unmatched,
                        "name_affinity": affinity,
                        "cardinality": "one_to_one" if source["profiles"][field]["candidate_key"] else "many_to_one",
                        "suggested_link_type_id": _slug(f"{source['asset_id']}_{field}_to_{target['asset_id']}"),
                    })
    suggestions.sort(key=lambda item: (
        _CONFIDENCE_RANK[item["confidence"]],
        -item["containment"],
        -item["rows_joined"],
        item["source_asset_id"],
        item["source_field"],
        item["target_asset_id"],
    ))
    return {
        "suggestions": suggestions[:limit],
        "truncated": len(suggestions) > limit,
        "assets": [
            {
                "asset_id": item["asset_id"],
                "rows": item["rows"],
                "candidate_keys": [field for field, profile in item["profiles"].items() if profile["candidate_key"]],
            }
            for item in prepared
        ],
    }


# ---------------------------------------------------------------------------
# Answerability
# ---------------------------------------------------------------------------

# Question words and analysis verbs: they ask how to compute, not what about,
# so the ontology does not need to cover them.
_QUESTION_STOPWORDS = {
    "a", "about", "across", "after", "all", "an", "and", "any", "are", "as", "at", "average", "avg",
    "be", "before", "between", "by", "can", "count", "did", "do", "does", "during", "each", "every",
    "find", "for", "from", "get", "give", "had", "has", "have", "how", "i", "in", "into", "is", "it",
    "its", "last", "list", "many", "max", "maximum", "me", "mean", "median", "min", "minimum", "most",
    "much", "my", "of", "on", "or", "our", "over", "per", "please", "show", "sum", "tell", "than",
    "that", "the", "their", "them", "there", "these", "this", "those", "to", "top", "total", "under",
    "us", "was", "we", "were", "what", "when", "where", "which", "who", "whose", "why", "will",
    "with", "within", "without", "you", "your", "least", "highest", "lowest", "greatest", "biggest",
    "largest", "smallest", "number", "amount", "value", "values", "rank", "ranked", "sorted", "order",
    "compare", "versus", "vs", "since", "until", "today", "yesterday", "week", "month", "year",
    "quarter", "day", "days", "weeks", "months", "years", "recent", "latest", "current", "now",
}


def question_terms(question: str) -> List[str]:
    terms: List[str] = []
    for token in _tokens(question):
        if token in _QUESTION_STOPWORDS or token.isdigit() or len(token) < 2:
            continue
        term = singular(token)
        if term in _QUESTION_STOPWORDS or term in terms:
            continue
        terms.append(term)
    return terms


def check_answerable(question: str, vocabulary: Sequence[Dict[str, Any]], *, threshold: float = 0.5) -> Dict[str, Any]:
    """How much of a question the ontology's names cover.

    ``vocabulary`` entries are ``{"kind", "id", "names": [...], ...}``; any extra
    keys are copied into each match. A cheap pre-flight an agent can run before
    querying, so it can ask the user to clarify instead of guessing. Lexical only:
    a synonym the ontology does not name is reported as uncovered.
    """
    terms = question_terms(question)
    index: Dict[str, List[Dict[str, Any]]] = {}
    for entry in vocabulary:
        reference = {key: value for key, value in entry.items() if key != "names"}
        seen = set()
        for name in entry.get("names") or []:
            for token in _tokens(str(name)):
                term = singular(token)
                if term in _GENERIC_TOKENS or term in seen:
                    continue
                seen.add(term)
                index.setdefault(term, []).append(reference)
    covered = []
    uncovered = []
    hits: Dict[str, int] = {}
    for term in terms:
        matches = index.get(term) or []
        if matches:
            covered.append({"term": term, "matches": matches[:10]})
            for match in matches:
                object_type_id = match.get("object_type_id") or (match["id"] if match.get("kind") == "object_type" else None)
                if object_type_id:
                    hits[object_type_id] = hits.get(object_type_id, 0) + 1
        else:
            uncovered.append(term)
    coverage = round(len(covered) / len(terms), 3) if terms else 0.0
    answerable = bool(terms) and coverage >= threshold and bool(hits)
    if not terms:
        guidance = "The question names nothing to look up; ask what it is about."
    elif answerable and not uncovered:
        guidance = "Every term maps to the ontology."
    elif answerable:
        guidance = "Most terms map to the ontology; confirm what these mean before answering: " + ", ".join(uncovered) + "."
    else:
        guidance = "The ontology does not cover this question well; ask the user to clarify or connect data for: " + ", ".join(uncovered or terms) + "."
    return {
        "terms": terms,
        "covered": covered,
        "uncovered": uncovered,
        "coverage": coverage,
        "threshold": threshold,
        "answerable": answerable,
        "object_types": [object_type_id for object_type_id, _ in sorted(hits.items(), key=lambda item: (-item[1], item[0]))],
        "guidance": guidance,
    }

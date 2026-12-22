"""The health run and the write path agree on every value, for every base type and rule.

I8 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22. The platform checks a property value in two
places: on write (`runtime.validate_object_properties`) and over stored data (the health
run). Each had its own type check, and they disagreed:

  * `json`: the health run accepted only an object, so a list or a string that every
    write accepts was reported as a type mismatch.
  * `geopoint` / `geoshape`: the health run accepted any string, so a value every write
    refuses passed the run.
  * `vector`: documented as a float array (`ontology_core.FOUNDRY_BASE_TYPES`), but mapped
    to the runtime type `string`, so every write of a vector was refused and text was
    accepted in its place.

The run now asks the write path's own check, `vector` maps to `array`, and this test
compares the two verdicts over every base type the platform allows and a spread of
values, and over the six value rules.

  python oms/test_ontology_type_agreement.py
"""
import itertools
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'agreement.db')}"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import models, ontology_core, ontology_health, runtime  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


TYPE = models.ObjectType(id="t", display_name="T", description="", properties={}, project_id="p", created_at=0, updated_at=0)
VALUES = [
    "text", "", "2026-12-22", "2026-12-22T09:00:00Z", 0, 7, -3, 1.5, True, False,
    [], [0.1, 0.2], ["a"], {}, {"a": 1}, {"type": "Point", "coordinates": [126.97, 37.56]},
    {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}, "u4pruy",
]


def write_accepts(spec, value):
    return runtime.validate_object_properties(TYPE, {"p": value}, schema={"p": spec}) == []


def health_type_accepts(spec, value):
    return runtime._matches_type(value, runtime._schema_type(spec))


def health_rule_failures(spec, value):
    return ontology_health._rule_failures(ontology_health._value_rules({"p": spec}).get("p"), value)


base_types = sorted(ontology_core._allowed_property_types())
compared = 0
for base_type, value in itertools.product(base_types, VALUES):
    for spec in ({"base_type": base_type}, {"type": ontology_core._runtime_schema_type(base_type), "base_type": base_type}):
        write = write_accepts(spec, value)
        health = health_type_accepts(spec, value) and not health_rule_failures(spec, value)
        check(write == health, f"{base_type} / {value!r}: write {'accepts' if write else 'refuses'}, health {'accepts' if health else 'flags'}", spec)
        compared += 1
check(compared == len(base_types) * len(VALUES) * 2, "every base type was compared with every value", compared)

RULES = [
    {"type": "string", "enum": ["A", "B"]},
    {"type": "string", "pattern": "^[A-Z]+$"},
    {"type": "string", "min_length": 2, "max_length": 4},
    {"type": "number", "minimum": 0, "maximum": 10},
    {"type": "integer", "minimum": 1},
    {"type": "array", "min_length": 1, "max_length": 2},
    {"type": "string", "enum": ["A"], "status": "archived"},
]
RULE_VALUES = ["A", "C", "ab", "ABCDE", "", -1, 0, 5, 11, 2.5, [], [1], [1, 2, 3], True, None]
for spec, value in itertools.product(RULES, RULE_VALUES):
    if value is None:
        continue
    write_errors = runtime.validate_object_properties(TYPE, {"p": value}, schema={"p": spec})
    if not health_type_accepts(spec, value):
        check(write_errors, f"{spec} / {value!r}: a type the run refuses, the write refuses", write_errors)
        continue
    failures = health_rule_failures(spec, value)
    check(len(failures) == len(write_errors), f"{spec} / {value!r}: the same number of broken rules", (failures, write_errors))

check(write_accepts({"base_type": "vector"}, [0.1, 0.2]) and not write_accepts({"base_type": "vector"}, "0.1,0.2"),
      "a vector is a float array on write, as documented, and text is refused")
check(ontology_core._runtime_schema_type("vector") == "array", "vector maps to the runtime type array")
check(write_accepts({"base_type": "json"}, [1, 2]) and health_type_accepts({"base_type": "json"}, [1, 2]),
      "a list in a json property is accepted by both")
check(not write_accepts({"base_type": "geopoint"}, "u4pruy") and not health_type_accepts({"base_type": "geopoint"}, "u4pruy"),
      "a string in a geopoint property is refused by both")

print(f"ontology type agreement: {passed} checks passed")

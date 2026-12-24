"""A large model is read and written in time that grows with its size (I32).

PLAN_MIDTERM_2026-12-24 P16. Reading a 1,500-class OWL model took 14 seconds, because three
steps compared every class with every other: a class's inherited properties walked every
property spec for every ancestor, inverse properties were searched across the whole graph once
per property, and object properties were checked against a list of datatype properties. The
export searched every link for every class. Each is now an index read once.

Timing a test is unreliable, so this counts term comparisons on reading, and reads of link
types on writing, instead: when the model doubles,
a step that compares everything with everything does four times the work, and a step that uses
an index does about twice. The check allows less than three.

  python oms/test_interchange_scaling.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def model(size):
    lines = ["@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .", "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
             "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .", "@prefix ex: <https://example.org/big#> .",
             "@prefix sh: <http://www.w3.org/ns/shacl#> ."]
    for i in range(size):
        parent = f" ; rdfs:subClassOf ex:C{i // 2}" if i else ""
        lines.append(f'ex:C{i} a owl:Class ; rdfs:label "Class {i}"{parent} .')
        lines.append(f"ex:p{i} a owl:DatatypeProperty ; rdfs:domain ex:C{i} ; rdfs:range xsd:string .")
        lines.append(f"ex:l{i} a owl:ObjectProperty ; rdfs:domain ex:C{i} ; rdfs:range ex:C{(i * 7) % size} .")
        if i % 10 == 0:
            lines.append(f"ex:back{i} owl:inverseOf ex:l{i} .")
        if i % 3 == 0:
            # A property that only a SHACL shape declares, read by the shape step.
            lines.append(f"ex:S{i} a sh:NodeShape ; sh:targetClass ex:C{i} ; "
                         f"sh:property [ sh:path ex:code{i} ; sh:datatype xsd:string ; sh:maxCount 1 ] .")
    return "\n".join(lines)


def comparisons(step):
    counted = [0]
    original = oi.IRI.__eq__

    def counting(self, other):
        counted[0] += 1
        return original(self, other)

    oi.IRI.__eq__ = counting
    try:
        result = step()
    finally:
        oi.IRI.__eq__ = original
    return counted[0], result


class CountingLink(dict):
    """A link type that counts how often the writer reads it."""
    reads = 0

    def get(self, key, default=None):
        CountingLink.reads += 1
        return super().get(key, default)


def link_reads(manifest):
    counted = dict(manifest, link_types=[CountingLink(link) for link in manifest["link_types"]])
    CountingLink.reads = 0
    oi.export_manifest(counted, package_id="big", version="1.0.0", fmt="turtle")
    return CountingLink.reads


sizes = (300, 600)
reads, writes, manifests = [], [], {}
for size in sizes:
    triples = oi.parse_turtle(model(size))
    count, result = comparisons(lambda: oi.triples_to_manifest(triples, package_id="big"))
    reads.append(count)
    manifests[size] = result.manifest
    writes.append(link_reads(result.manifest))

check(len(manifests[600]["object_types"]) == 600 and len(manifests[600]["link_types"]) > 500,
      "the model is read whole", {k: len(v["object_types"]) for k, v in manifests.items()})
check(reads[1] < 3 * reads[0], "I32: reading twice the classes takes less than three times the comparisons", reads)
check(writes[1] < 3 * writes[0], "I32: writing twice the classes takes less than three times the comparisons", writes)
deep = manifests[600]["object_types"][-1]
check(len(deep["properties"]) > 5, "a deep class still inherits its ancestors' properties", sorted(deep["properties"]))
shaped = next(item for item in manifests[600]["object_types"] if item["id"] == "C3")
check(any(name.startswith("code3") for name in shaped["properties"]), "a property only a shape declares is read", sorted(shaped["properties"]))
check(oi._escape('a"b\\c\nd\re\tf\x01g\x1fh') == 'a\\"b\\\\c\\nd\\re\\tf\\u0001g\\u001Fh', "the writer's escaping is unchanged")
out = oi.export_manifest(manifests[300], package_id="big", version="1.0.0", fmt="turtle")
back = oi.triples_to_manifest(oi.parse_turtle(out), package_id="big").manifest
check(back["object_types"] == manifests[300]["object_types"] and back["link_types"] == manifests[300]["link_types"],
      "the export still reads back the same")

print(f"interchange scaling: {passed} checks passed (reads {reads}, writes {writes})")

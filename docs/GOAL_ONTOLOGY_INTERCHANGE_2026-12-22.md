# Goal · Other projects join through standard ontologies, and the ontology is checked against proven methods

22 December 2026 · Starting point 3e733a3 · Branch claude/ontology-interop

Stated by Jeehoon on 22 December 2026: improve the project so that other projects can be
added onto it, make the ontology work correctly, and research established ontology methods
where that helps.

## Where things stood

A package (`ontology_packages`) moved an ontology between projects on this platform and
nowhere else: its manifest is a format of ours. Bringing in a model from anywhere else meant
retyping it. The checks on an ontology were the platform's own -- the health run
(`ontology_health`, 16 finding codes), write-time property constraints
(`runtime.validate_object_properties`) and manifest validation (`_validate_manifest`) -- and
none was measured against a published method.

## Methods used

- **OWL 2** ([W3C Recommendation, second edition, 11 December 2012](https://www.w3.org/TR/owl2-overview/))
  for the model: classes, datatype properties with a domain and an XML Schema range, object
  properties, and functional / inverse-functional properties for cardinality. The overview
  lists Turtle among OWL 2's syntaxes.
- **SHACL Core** ([W3C Recommendation, 20 July 2017](https://w3.org/TR/shacl/)) for the rules a
  valid instance must meet. Its core constraints `sh:minCount`, `sh:maxCount`, `sh:datatype`,
  `sh:class`, `sh:minInclusive`, `sh:maxInclusive`, `sh:minLength`, `sh:maxLength`,
  `sh:pattern` and `sh:in` match the constraints a property here can declare. Its
  validation report (one `sh:ValidationResult` per failure, naming the focus node, path,
  value, source constraint component and severity) is the shape I3 adopts.
- **Turtle** ([W3C Recommendation, 25 February 2014](https://www.w3.org/TR/2014/REC-turtle-20140225/))
  and JSON-LD as the two syntaxes, read and written without adding a dependency.
- **The OOPS! pitfall catalogue** ([oops.linkeddata.es/catalogue.jsp](http://oops.linkeddata.es/catalogue.jsp),
  María Poveda-Villalón et al.): 41 recurring modelling mistakes, P01 to P41, each graded
  critical, important or minor. I5 implements the ones that apply to this model.

## Conditions

| id | condition | state | evidence |
| --- | --- | --- | --- |
| **I1** | A package version exports as OWL 2 + SHACL in Turtle and in JSON-LD; the export is deterministic, and read back it is the same manifest with the same sha256 checksum | **Met** | `GET /ontology-packages/{id}/versions/{v}/export/rdf`, `oms/app/ontology_interchange.py`; `python oms/test_ontology_interchange.py` (round trip in both syntaxes) |
| **I2** | A file this platform never wrote (OWL, RDFS and SHACL, in Turtle or JSON-LD) becomes a valid package version; the standard triples alone carry every class, property, base type, required flag, value rule and link cardinality; whatever has no manifest form is reported, not dropped | **Met** | `POST /ontology-packages/{id}/versions/import-rdf`; the same test: standard-only import, a hand-written foreign model with subclasses, a union domain, an inverse pair and eight kinds of report note, then publish and install into another project with the imported pattern enforced on write |
| **I3** | Data already stored is checked against every declared value rule (enum, pattern, minimum, maximum, lengths), not only data written after the rule; the result is reported in SHACL's validation-report shape | **Open** | Today the rules are enforced on write only, so a rule added later never looks at existing objects, and the health run checks type and required-ness but none of the six value rules |
| **I4** | Manifest validation rejects what install would get wrong: an unknown property base type, a primary key on a non-key type, an action parameter naming a missing object type, duplicate link ids, and a cycle among package dependencies | **Open** | `_validate_manifest` checks ids, primary-key presence, link endpoints, cardinality and that dependencies are published |
| **I5** | The ontology pitfalls from the OOPS! catalogue that apply here are detected, each under its catalogue code: at least P04 (unconnected elements), P08 (missing annotations), P13 (inverse relationships not declared), P22 (mixed naming conventions) and P32 (several classes with the same label) | **Open** | The health run reports MISSING_DESCRIPTION, which is P08 in part; nothing else on the list |
| **I6** | Adding another project's model has a written path, from file to installed package, that a test runs end to end | **Met** | [ADDING_A_PROJECT.md](ADDING_A_PROJECT.md); `oms/ontology_cli.py import-rdf` / `export-rdf`; the HTTP half of `test_ontology_interchange.py` |

## Limits

The Turtle reader covers the grammar's statements, prefixes (both spellings), base IRIs,
prefixed names, blank-node property lists, collections and every literal form. It does not
resolve relative IRIs with the full RFC 3986 algorithm, and it does not read RDF/XML, the
one syntax OWL 2 requires of conformant tools; a file in RDF/XML has to be converted first.
Input is limited to 5 MB and 64 levels of nesting because the caller chooses the file.

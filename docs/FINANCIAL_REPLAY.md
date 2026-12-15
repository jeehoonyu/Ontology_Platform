# Historical financial links pilot

Use this offline tool to inspect which securities a reviewed story linked to at a chosen time. It uses synthetic evidence only. A link describes an association. It does not establish a price impact or predict a return.

## Replay a correction

Run these commands from the repository root with Python 3.12.

```sh
python oms/financial_replay.py --story story-1 --cutoff 2026-03-15T00:00:00Z
python oms/financial_replay.py --story story-1 --cutoff 2026-04-02T00:00:00Z
python oms/financial_replay.py --score
python oms/test_financial_replay.py
```

| Knowledge cutoff | Expected listing | Evidence IDs |
| --- | --- | --- |
| February 1 | None | Disclosure pending |
| March 15 | XNAS:DEMOA | r1, sA, lA |
| April 2 | XNAS:DEMOB | r2, sB, lB |
| June 1 | None | Retraction reviewed |

Add `--effective 2026-01-01T00:00:00Z` to ask what was true on January 1 using evidence known by the cutoff. The effective date defaults to the cutoff. Both arguments require an explicit UTC offset. The tool normalizes them to UTC.

## Read the evidence

Each result follows a story to an issuer, then a security and finally an exchange listing. The output includes the three source records. Each record needs a stable ID, a synthetic license, evidence, approval, and publication, arrival, availability and review times at or before the cutoff. Validity includes the start and excludes the end.

Append a correction with a new ID and a reference to its predecessor in `supersedes`. Keep the earlier fact in place. A reviewed retraction ends the chain. The pilot omits ambiguous ownership or ticker matches. Prospective replay excludes backfills.

The [frozen sample](../oms/financial_sample.json) includes 30 expected results. The scorer compares issuer, security, listing and evidence IDs in order and exits with a failure on differences. The test pins the canonical input hash. Use a separate synthetic pack with `--pack` for experiments.

The pilot covers manual mappings and historical replay from the [financial roadmap](https://github.com/jeehoonyu/Ontology_Platform/blob/codex/financial-ontology-roadmap/docs/FINANCIAL_ONTOLOGY_ROADMAP.md). Licensed news ingestion, engine comparison, model scoring and external trading systems remain separate research work.

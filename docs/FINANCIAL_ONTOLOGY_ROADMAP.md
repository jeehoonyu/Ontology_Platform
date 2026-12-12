# Financial ontology and news sentiment integration plan

Proposed 2026-12-12 · Research only · No engine selected or feature admitted

[Ontology Platform](https://github.com/jeehoonyu/Ontology_Platform) and [news-sentiment-model](https://github.com/jeehoonyu/news-sentiment-model) share P0–P7. Update both copies together. Each copy ends with a repository-specific implementation checklist.

## Decision and ownership

First establish whether we can reconstruct which securities a story affected using only evidence available at a historical cutoff. Then measure whether that context improves results over simpler mappings. Success on the first question does not establish predictive value.

The [terminal plan on dev](https://github.com/jeehoonyu/Swing_Trade_Algorithm/blob/dev/equity_research_terminal_plan.md), especially M20-T01 through T09, owns downstream requirements. Pin its revision and resolve DP5 before locking the study. These proposed tasks do not mark trading milestones complete.

| Owner | Deliverable | Boundary |
| --- | --- | --- |
| Ontology Platform | Dated identity mappings, reviewed relationships, evidence and engine comparison | Candidate links stay outside verified results |
| news-sentiment-model | Story grouping, target-specific scores and evaluation adapters | No future returns available to scoring |
| Equity terminal | Official point-in-time store, session features, study registration, admission and export | Independently validate imported observations |
| pitcore and swingchart | Shared export schema and independent consumer | No direct product imports or live ontology dependency during replay |

## P0 — Freeze the benchmark before tuning

1. Build at least 30 synthetic CI cases covering ticker reuse, dual listings, mergers, a subsidiary sale, late disclosure, corrections, holidays, daylight saving, duplicate headlines, changed numbers, conflicting sources and unknown entities.
2. Start the research sample with 500 distinct licensed story clusters across sectors, vendors and market conditions. Measure ordinary and adversarial cases separately. Keep restricted text and credentials outside Git. Publish permitted hashes and synthetic substitutes.
3. Two reviewers independently label issuer, dated security, relationship direction, effective interval, first knowable time, cluster, evidence and expected abstentions. Adjudicate disagreements and retain guideline versions. Label target sentiment separately for a stated horizon from a holder's perspective. Future returns cannot define human sentiment truth.
4. Split chronologically into development, validation and sealed test periods. Quarantine clusters spanning boundaries, purge overlapping label windows and reserve unseen issuers. Freeze IDs, dates, prompts, selection rules and minimum support per slice before opening the test set. Keep prospective M20 evidence separate.
5. Deliver a manifest, predictions, per-case differences and scorecard. Record both Git revisions, data hashes, engine and scorer versions, configuration, model training cutoffs, calendar, seed, review time and cost. Require offline reproduction of deterministic outputs.

### Proposed gates for review before P1

These are targets. No measured accuracy is claimed. Report counts, coverage, abstention rate and 95% cluster-bootstrap intervals. Expand the sample when uncertainty spans a threshold. A small CI suite cannot establish production accuracy.

| Measure | Target | Scoring rule |
| --- | ---: | --- |
| Issuer identification | ≥99% | Exact set on answerable stories including abstentions as misses |
| Security mapping | ≥99.5% | Correct dated security on resolvable cases |
| Relationship precision / recall | ≥97% / ≥90% | Directed endpoints, type and effective interval |
| Event classification | ≥90% macro F1 | Fixed taxonomy and per-class counts |
| Duplicate detection | ≥98% F1 | Pairwise copy decisions with hard negatives |
| Time leakage, unsupported verified links, duplicate writes | 0 observed | Block on any counterexample |
| Traceability and deterministic replay | 100% | Evidence and identical canonical output under pinned inputs |

Report ambiguous-case false links, property-type accuracy and key stability separately. Require every identity regression to pass. Insufficient evidence on a critical slice stays inconclusive.

## P1 — Establish the baseline and repair identity

Run the current generator unchanged first. A local synthetic probe selected p_negative when item_id repeated across targets or horizons. Reproduce on the pinned default branch. Compare against explicit mappings. Preserve failing examples.

Prefer a declared business key. Reject null, conflicting or mutable components. Require review when no safe key exists. Test reordered rows, partial batches, repeated ingestion, revised stories and new model versions. Compare before and after on development data. Prepare a reversible ID migration and verify references before rollout.

## P2 — Implement the historical contract

| Record | Required semantics |
| --- | --- |
| Issuer, security, listing | Separate stable IDs with dated exchange, ticker and issuer mappings |
| Article revision | Vendor, item ID, revision, content hash, published, first seen and available times, backfill flag, license tags |
| Assertion | Directed endpoints, type, effective and knowledge intervals, evidence ID, method, confidence and review state |
| Story membership | Cluster ID and membership known at the cutoff |
| Score | Article revision, target kind and ID, horizon, scorer ID/version, configuration digest, probabilities where available, value, confidence, available time and lineage |

Use UTC and half-open intervals. Effective time describes when a fact applies. Knowledge time describes when the system could use that version. Append corrections with a supersession reference. Check both intervals. Derived records cannot precede their latest required input, review or computation. Preserve actual arrival times and exclude BACKFILLED items from prospective evidence.

A supply contract effective January 1, disclosed March 10 and corrected April 2 must be absent in February and show the original disclosure on March 15. Replaying March 15 after April 2 must reproduce the March result. Fail closed on missing availability or licensing metadata.

## P3 — Compare interchangeable engines

Build one adapter interface for proposing schema mappings, resolving entities at a cutoff and retrieving evidence-backed edges. Run explicit mappings, native generation, pinned [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) and NVIDIA drafts with local historical storage and review. Record unsupported functions and adapter effort separately.

Give every arm identical permitted schemas, metadata, review budgets and questions. Restrict logs and retrieval indexes to the cutoff. Disable external retrieval during replay. Record model access, training cutoff risks, reviewer edits, latency, cost per 1,000 cases and deployment requirements. Evaluate raw and reviewed results separately. General database benchmarks cannot establish financial accuracy.

## P4 — Select the implementation

Reject any arm failing hard integrity checks. Compare paired case differences, critical slices, reviewer minutes and recurring cost. Prefer the simplest passing approach if quality differences are inconclusive. Adopt NVIDIA generation if it improves results or materially reduces review work at equivalent quality. Keep a hybrid when local controls are needed. If none passes, restrict use to reviewed explicit mappings and gather more evidence.

Publish a decision record with versions, results, failures, residual risks and rollback steps. Rehearse switching to the previous approved mapping snapshot without rewriting historical decisions. Evaluate broader platform replacement separately.

## P5 — Integrate target-aware scoring

Start with issuer-linked equities. Keep commodity and country targets distinct. One story may have opposite labels for different targets. Derive a stable score ID from canonical serialization of vendor, item ID, revision, target kind and ID, horizon, scorer ID/version and configuration digest. Different outputs under the same key raise a conflict.

Compare L0 dictionary, L1 finance encoder and optional L2 pinned LLM under M20-T03/T04. Keep L2 off by default. Preserve dictionary values separately. For probabilistic outputs validate the simplex and compute P(positive) minus P(negative). Keep confidence separate from polarity. Cache responses by full input and version. Enforce permitted use before sending text externally.

Report macro F1, per-class confusion, calibration, coverage and errors by issuer, horizon and source. Test entity masking, training cutoffs, late stories and unresolved targets. Missing scores carry a reason and remain distinct from neutral. Join realized returns only in evaluation jobs.

## P6 — Deliver the terminal handoff

Follow M20-T02/T05/T06. The terminal groups eligible stories by issuer and session, applies confidence and novelty weighting, then maps to eligible securities. Use the pinned exchange calendar and session cutoff. Require available_time <= as_of_time. Late scores enter the next eligible session. Use next-session close for M20 study entry. Keep the news module's next-open labels in a separate experiment.

The terminal publishes versioned Parquet under pitcore's planned news_sentiment_v1 schema. Cover security_id, session, as_of_time, available_time, sentiment_value, confidence, n_clusters, sentiment_surprise, news_volume_z, null reason, scorer IDs, swing-export admission state, restrictive license tags, build ID and code_version. Take exact names and types from the pinned schema when available.

Round-trip synthetic rows through the independent reader. Reject future rows, unknown versions, missing lineage and action, position, target or trade fields. Verify null handling and license propagation. Show contributing articles and confidence under M20-T09. Block release until downstream contract tests pass.

## P7 — Test incremental value and monitor

Register DP5 and the prospective start under M20-T01 before collecting forward evidence. Freeze baseline, horizons, costs, leakage checks and admission rules. Compare the following arms offline with identical universe, timing, scorer where applicable, costs and splits.

| Arm | Inputs |
| --- | --- |
| A | Existing baseline alone |
| B | A plus sentiment with reviewed direct mappings |
| C | B plus native ontology context |
| D | B plus NVIDIA-assisted context |

Run M20-T07 event studies, rank IC by horizon, paired differences, turnover, drawdown and net results after costs. Remove sentiment and ontology features separately. Report uncertainty and missing coverage. Never tune on sealed or prospective data.

Apply M20-T08 separately per horizon, including at least 12 months of eligible forward item dates, matured labels and the ten-window rule. Longer horizons may require more time. Insufficient evidence stays research-only. The swing engine validates independently even after terminal admission.

Monitor freshness, unknown issuers, link precision audits, duplicates, score drift, revisions and replay parity. On leakage or broken provenance quarantine the batch, disable export, revert to an eligible approved snapshot or omit the feature, and replay affected sessions before readmission.

## Ontology Platform implementation queue

- [ ] O1 (P0) Add synthetic fixtures, expected answers and a local scorer under oms. Start with a manually reviewed mapping control. Verify a deliberately wrong issuer and a future edge both fail. Share anonymized fixture IDs with newsent.
- [ ] O2 (P1) Exercise oms/app/ontology_generator.py through draft, validation and apply. Use one item, two targets and two horizons. Vary probabilities across rows. Require four distinct stable identities after shuffle and retry. Verify the pipeline in oms/app/data_plane.py preserves the declared key.
- [ ] O3 (P2) Add assertion history and evidence queries. Test disclosure boundaries one instant before, at and after publication. Verify corrections preserve prior snapshots and unreviewed links cannot enter the verified export.
- [ ] O4 (P3–P4) Run adapters in isolated environments against the frozen pack. Publish the scorecard and engine decision before expanding general Auto Ontology feature work.
- [ ] O5 (P5–P7) Exchange a synthetic revision and its eligible issuer links with newsent. Check score lineage on return. Require the same historical result after a later correction, then rehearse rollback.

First review package includes the baseline manifest, failing ID example, dated relationship fixture and proposed contract. Keep generator fixes in a separate change so the baseline remains reproducible.

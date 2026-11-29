# Public dataset benchmark

This benchmark compares append-only BM25 with governed retrieval on the
[LongMemEval-Cleaned Oracle dataset](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)
and [LoCoMo](https://github.com/snap-research/locomo). It measures evidence
retrieval. It does not generate or score answers.

## Reproduce

Run from the repository root with Python 3.9+ and SQLite FTS5 available.

```sh
python3 scripts/evaluate_public_benchmarks.py --download
python3 -B scripts/evaluate_public_benchmarks.py --download --json
python3 -B scripts/evaluate_public_benchmarks.py --markdown
python3 -B -m unittest discover -s tests -p test_public_benchmarks.py
```

`--download` reuses validated JSON in the cache when present. Use
`--force-download` to refresh it, or `--cache-dir PATH` to choose a different
local directory. Without `--download`, the runner uses two synthetic
LongMemEval questions and one synthetic LoCoMo conversation and makes no network
requests. JSON output retains full-precision scores and dataset SHA-256 digests.

## Method

Both variants index the same source documents with SQLite FTS5 BM25. The
tokenizer deduplicates terms case-insensitively and selects up to 24, placing
content terms first while keeping function words when space permits. Each
LongMemEval question and each LoCoMo conversation gets a temporary vault per
variant. The baseline stores each document as active with a constant
`Conversation evidence` summary and performs flat BM25 retrieval. The governed
variant extracts single-valued states from attributed clauses. It recognizes
residence, jobs, performance
times, routine frequency, counts, budgets, loan pre-approvals, named tools,
projects, and favorites. The speaker, subject, and any qualifier such as a race
distance or activity distinguish slots. The rules normalize values such as
written counts, currency amounts, and race times before checking for change.
In-turn context can resolve a reference such as “ones” when the same turn
names the category.

A different value observed in another session on a strictly later calendar
day closes the older version. Same-day conflicts remain peers. A turn with
multiple extracted states remains available until each has a replacement.
The governed variant also uses same-session neighboring turns to generate
summaries of up to 24 content words for conversational turns. A second pass
can link observations across days and sessions when the speaker states a
change and the context overlaps, or when overlapping assertions report a
different scalar value. Multi-state turns retain the original replacement
rule. Historical search uses each turn's inferred validity window and
supersession links. Comparison queries at the final horizon can retrieve
superseded turns alongside active turns.

For current queries over conversational turns, the Hub combines BM25,
IDF-weighted query coverage, attributed assertions, and source dates. A
higher-ranked trusted turn may shadow a sufficiently overlapping turn
from an older session for that query. This leaves the stored notes intact.
Historical and comparison queries bypass this ranking. LoCoMo's structured
summaries and observations continue to use BM25 with validity windows.

LongMemEval uses its question timestamp as the default horizon. LoCoMo uses the
last conversation day since it supplies no QA timestamp. A supported absolute
date after “as of,” “through,” or “before” in either question can narrow that
horizon. “Before” excludes the named date. The index and state extractor
operate only on source IDs, sessions, timestamps, text, and speakers.
Benchmark queries enter the retrieval stage. Answer annotations enter the
scoring stage.

- **LongMemEval-Cleaned Oracle.** The runner indexes the turns in each supplied
  haystack. Knowledge-update relevance comes from `has_answer` turns in the
  newest annotated answer session by timestamp. Stale contamination is the
  fraction of questions with an older annotated answer turn in the first five
  results, among questions with both old and current labeled turns. Temporal
  Hit@5 uses the sessions containing marked evidence turns.
- **LoCoMo.** The runner indexes the provided summaries and individual
  observations, maps QA evidence IDs to their original sessions, and ranks each
  session once by its first retrieved document. The evaluated categories are
  single-hop (1), multi-hop (2), and temporal (3). Temporal Recall@5 is the
  mean fraction of gold evidence sessions retrieved in the first five.
- Hit@k needs at least one relevant result. MRR is the mean reciprocal rank of
  the first relevant result, counting misses as zero. Questions without
  mappable evidence are omitted from scoring and counted below.

## Observed results

Both runs used the same dataset snapshots on 2026-11-29. LongMemEval Oracle
contains 500 rows, including 78 knowledge-update and 133 temporal-reasoning
questions. LoCoMo contains 10 conversations and 1,986 QA rows, including 282
single-hop, 321 multi-hop, and 96 temporal questions. The tables use the
scorable denominators and the precision of the JSON output. The current
baseline uses the 24-term tokenizer and a constant summary. The prior
baseline used the 12-term tokenizer and body excerpts as summaries.

### LongMemEval-Cleaned Oracle

| Subset | Metric | N | Baseline before | Baseline after | Governed before | Governed after |
|---|---|---:|---:|---:|---:|---:|
| knowledge-update | Latest-Fact Hit@1 | 72 | 0.3055555555555556 | 0.3055555555555556 | 0.3055555555555556 | 0.5555555555555556 |
| knowledge-update | Latest-Fact Hit@5 | 72 | 0.8333333333333334 | 0.8472222222222222 | 0.8333333333333334 | 0.8611111111111112 |
| knowledge-update | MRR | 72 | 0.5204038880509468 | 0.5338633838021093 | 0.5227187028657617 | 0.6943834714668048 |
| knowledge-update | Stale-Fact Contamination Rate@5 | 70 | 0.7571428571428571 | 0.7571428571428571 | 0.7142857142857143 | 0.3142857142857143 |
| temporal-reasoning | Hit@1 | 132 | 0.9393939393939394 | 0.9242424242424242 | 0.9393939393939394 | 0.9696969696969697 |
| temporal-reasoning | Hit@5 | 132 | 1 | 1 | 1 | 1 |
| temporal-reasoning | MRR | 132 | 0.9684343434343434 | 0.9589646464646465 | 0.9684343434343434 | 0.9835858585858586 |

### LoCoMo

| Subset | Metric | N | Baseline before | Baseline after | Governed before | Governed after |
|---|---|---:|---:|---:|---:|---:|
| single-hop | Hit@1 | 282 | 0.34397163120567376 | 0.32978723404255317 | 0.34397163120567376 | 0.35106382978723405 |
| single-hop | Hit@5 | 282 | 0.7375886524822695 | 0.7375886524822695 | 0.7375886524822695 | 0.7375886524822695 |
| single-hop | MRR | 282 | 0.5102195589074747 | 0.5067681573861174 | 0.5102195589074747 | 0.5173105667963549 |
| multi-hop | Hit@1 | 320 | 0.54375 | 0.55625 | 0.54375 | 0.55625 |
| multi-hop | Hit@5 | 320 | 0.815625 | 0.815625 | 0.815625 | 0.81875 |
| multi-hop | MRR | 320 | 0.6685076144707084 | 0.6755370125531996 | 0.6679867811373751 | 0.6787582452837677 |
| temporal | Hit@1 | 92 | 0.30434782608695654 | 0.30434782608695654 | 0.30434782608695654 | 0.30434782608695654 |
| temporal | Hit@5 | 92 | 0.6195652173913043 | 0.6304347826086957 | 0.6195652173913043 | 0.6521739130434783 |
| temporal | MRR | 92 | 0.43974691366138735 | 0.43760113445389226 | 0.43974691366138735 | 0.44450234844399605 |
| temporal | Temporal Recall@5 | 92 | 0.4780020703933747 | 0.4847955486542443 | 0.4780020703933747 | 0.4997412008281574 |

## Interpretation

| Dataset | Documents | Topic-tagged before → after | Superseded before → after | Scored earlier cutoffs |
|---|---:|---:|---:|---:|
| LongMemEval-Cleaned Oracle | 5,200 | 41 → 41 | 7 → 63 | 0 |
| LoCoMo | 2,813 | 16 → 16 | 0 → 0 | 1 |

Governed stale contamination fell from 50/70 to 22/70. Latest-Fact Hit@1
increased from 22/72 to 40/72 and Hit@5 from 60/72 to 62/72. MRR exceeded
the 0.68 acceptance threshold and remained below the 0.70 stretch target.
Temporal-reasoning Hit@5 stayed at 1 and its MRR rose. Every reported
LoCoMo governed metric held or improved relative to the previous run.
The synthetic control still retrieves the older residence at its historical
cutoff. Its current stale contamination is 0/1 with governance and 1/1
under the baseline. The other synthetic scores are identical across runs.

LongMemEval Oracle already supplies evidence sessions, which makes its
session-level top-five hit rate easier to saturate. LoCoMo session-level hits
can give credit despite incomplete evidence within a session, and a multi-hop
hit can cover only one supporting session. The adapter estimates start dates
from session timestamps. Reporting delays can shift the estimated window.
Overlap-based supersession and shadowing can suppress unrelated or still valid
claims within a turn. The scores apply to these snapshots and preprocessing.
The full JSON reports for this run are local under
`reports/upgrade-checks/public-dataset-benchmark/`.

## Dataset provenance and redistribution

The source snapshots had these SHA-256 digests.

| File | SHA-256 |
|---|---|
| `longmemeval_oracle.json` | `821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c` |
| `locomo10.json` | `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4` |

The LongMemEval-Cleaned dataset card lists MIT. LoCoMo is used here for
noncommercial research under its [CC BY-NC 4.0 license](https://github.com/snap-research/locomo/blob/main/LICENSE.txt).
The raw dataset files stay in the gitignored local `evals/datasets/cache/`
directory. This repository redistributes neither dataset. The temporary
vaults and their indexes are cleaned up after each comparison.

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

Both variants index the same documents with the Hub's SQLite FTS5 BM25 and
query tokenizer. Each LongMemEval question and each LoCoMo conversation gets
its own temporary vault per variant. The baseline stores every document as
active and queries the flat index. The governed variant derives validity windows
from recording dates and passes the question horizon to the Hub's historical
search and topic adjudication. A deliberately narrow recognizer assigns
`topic_key` to complete, single-valued state statements about residence,
employer, job title, or project name. A different value observed on a later
unambiguous day supersedes the older version. Conflicting values on the same
day remain peers.

LongMemEval uses its question timestamp as the default horizon. LoCoMo uses the
last conversation day since it supplies no QA timestamp. A supported absolute
date after “as of,” “through,” or “before” in either question can narrow that
horizon. “Before” excludes the named date. The adapter reads neither answer
strings nor evidence labels to construct documents, topics, or dates.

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

Run on 2026-11-29. LongMemEval Oracle contains 500 rows. The two selected
subsets contain 78 knowledge-update and 133 temporal-reasoning questions.
LoCoMo contains 10 conversations and 1,986 QA rows. The three selected
categories contain 282 single-hop, 321 multi-hop, and 96 temporal questions.
The tables use the scorable denominators and show scores to six decimal places.

### LongMemEval-Cleaned Oracle

| Subset | Metric | N | Baseline | Governed Hub |
|---|---|---:|---:|---:|
| knowledge-update | Latest-Fact Hit@1 | 72 | 0.305556 | 0.305556 |
| knowledge-update | Latest-Fact Hit@5 | 72 | 0.833333 | 0.833333 |
| knowledge-update | MRR | 72 | 0.520404 | 0.520404 |
| knowledge-update | Stale-Fact Contamination Rate@5 | 70 | 0.757143 | 0.757143 |
| temporal-reasoning | Hit@1 | 132 | 0.939394 | 0.939394 |
| temporal-reasoning | Temporal Hit@5 | 132 | 1.000000 | 1.000000 |
| temporal-reasoning | MRR | 132 | 0.968434 | 0.968434 |

### LoCoMo

| Subset | Metric | N | Baseline | Governed Hub |
|---|---|---:|---:|---:|
| single-hop | Hit@1 | 282 | 0.343972 | 0.343972 |
| single-hop | Hit@5 | 282 | 0.737589 | 0.737589 |
| single-hop | MRR | 282 | 0.510220 | 0.510220 |
| multi-hop | Hit@1 | 320 | 0.543750 | 0.543750 |
| multi-hop | Hit@5 | 320 | 0.815625 | 0.815625 |
| multi-hop | MRR | 320 | 0.668508 | 0.667987 |
| temporal | Hit@1 | 92 | 0.304348 | 0.304348 |
| temporal | Hit@5 | 92 | 0.619565 | 0.619565 |
| temporal | MRR | 92 | 0.439747 | 0.439747 |
| temporal | Temporal Recall@5 | 92 | 0.478002 | 0.478002 |

## Interpretation

| Dataset | Documents | Topic-tagged documents | Superseded documents | Scored queries with a cutoff before the final session day |
|---|---:|---:|---:|---:|
| LongMemEval-Cleaned Oracle | 5,200 | 0 | 0 | 0 |
| LoCoMo | 2,813 | 1 | 0 | 1 |

The narrow rule found no supersession chains in the real inputs. Knowledge-update
stale contamination was 53/70 for both variants. The single earlier LoCoMo
cutoff removed the first relevant result, at rank 6 in the baseline, on one
multi-hop question, lowering mean MRR by 0.000521. The synthetic control restores the
older residence at its historical cutoff and reduces current stale contamination
from 1/1 to 0/1. The real-data run gives no evidence of a recall benefit from
the current adapter.

LongMemEval Oracle already supplies evidence sessions, which makes its
session-level top-five hit rate easier to saturate. LoCoMo session-level hits
can give credit despite incomplete evidence within a session, and a multi-hop
hit can cover only one supporting session. BM25 measures token overlap.
Paraphrase, co-reference, implicit changes of state, and relative-date
arithmetic can all escape the lexical adapter. The results apply to the listed
subsets and preprocessing and do not measure end-to-end QA or compare with
published leaderboard scores.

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

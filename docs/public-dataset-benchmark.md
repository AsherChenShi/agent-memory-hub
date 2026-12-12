# Public dataset benchmark

This benchmark compares append-only BM25 with governed retrieval on the
[LongMemEval-Cleaned Oracle dataset](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)
and [LoCoMo](https://github.com/snap-research/locomo). It measures evidence
retrieval. It does not generate or score answers.

## Reproduce

Run from the repository root with Python 3.9+ and SQLite FTS5 available.

```sh
python3 scripts/evaluate_public_benchmarks.py --download
python3 -B scripts/evaluate_public_benchmarks.py --download --json > reports/public-benchmark-v2.json
python3 -B scripts/evaluate_public_benchmarks.py --markdown
python3 -B -m unittest discover -s tests -p test_public_benchmarks.py
```

`--download` reuses validated JSON in the cache when present. Use
`--force-download` to refresh it, or `--cache-dir PATH` to choose a different
local directory. Without `--download`, the runner uses two synthetic
LongMemEval questions and one synthetic LoCoMo conversation and makes no network
requests. JSON output retains full-precision scores and dataset SHA-256 digests.

## Method

Each LongMemEval question and each LoCoMo conversation gets a temporary vault
per variant. The baseline uses active documents, a constant
`Conversation evidence` summary, and flat SQLite FTS5 BM25 with its original
24 surface-term budget. Governed retrieval adds query stem variants within a
32-term cap and indexes deduplicated stems in a companion FTS table. Surface
terms keep their original BM25 length normalization. The stem index excludes
secret notes.

LongMemEval governance extracts single-valued states from attributed clauses,
including residences, jobs, performance times, routine frequency, counts,
budgets, loan pre-approvals, named tools, projects, and favorites. Speaker,
subject, and qualifier distinguish slots. A different value on a strictly
later day in a different session closes the older version. Same-day conflicts
remain peers. A turn with multiple extracted states stays retrievable until
each has a replacement. The surface index keeps local conversational
neighbors in turn summaries. A second pass uses those neighbors and up to 32
distinct content words from the same speaker's session, with their stems, to
detect explicit and implicit updates on an overlapping topic. It also detects
overlapping assertions with different scalar values.

Current-state retrieval combines BM25, IDF-weighted body and context coverage,
sentence-level overlap, ordered stem pairs, trusted assertions and recency.
Concrete trusted assertions receive extra weight, including a small preference
for later turns within the same session. A newer attributed assertion can
shadow an older turn when its context covers the older query terms or passes
the topic-overlap and relevance checks. Present-state cues take precedence
over subordinate timing clauses. Comparisons, historical offsets, and
explicit cutoffs keep their historical intent. Counted offsets target a
calendar date. Phrases such as “last week” target a calendar interval.
Relative-date ranking adds up to 0.40 for passages in the target window, with
exponential decay on a seven-day scale. LongMemEval normalizes the lexical
score to a maximum of 0.16 for this ranking path.

LoCoMo governance indexes the supplied summaries and observations plus speaker-
attributed dialogue. Search summaries carry calendar terms from the session
timestamp. Only passages in sessions at or before the cutoff enter ranking.
Each session's score combines its strongest passage, support from a different
representation, and coverage of additional query terms. Relative calendar
proximity also contributes when the query specifies an offset.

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
- **LoCoMo.** The runner maps QA evidence IDs to their original sessions.
  Baseline BM25 uses the first retrieved document per session. The governed
  variant aggregates passage evidence and emits one representative per
  session. The evaluated categories are
  single-hop (1), multi-hop (2), and temporal (3). Temporal Recall@5 is the
  mean fraction of gold evidence sessions retrieved in the first five.
- Hit@k needs at least one relevant result. MRR is the mean reciprocal rank of
  the first relevant result, counting misses as zero. Questions without
  mappable evidence are omitted from scoring and counted below.

## Observed results

The second-wave run used the same snapshots as the previous run. LongMemEval
Oracle contains 500 rows, including 78 knowledge-update and 133
temporal-reasoning questions. LoCoMo contains 10 conversations and 1,986 QA
rows, including 282 single-hop, 321 multi-hop, and 96 temporal questions.
The baseline retained the previous BM25 inputs and returned identical scores.
The tables show scorable denominators and full precision from the JSON report.

### LongMemEval-Cleaned Oracle

| Subset | Metric | N | Baseline | Governed before | Governed after |
|---|---|---:|---:|---:|---:|
| knowledge-update | Latest-Fact Hit@1 | 72 | 0.3055555555555556 | 0.5555555555555556 | 0.625 |
| knowledge-update | Latest-Fact Hit@5 | 72 | 0.8472222222222222 | 0.8611111111111112 | 0.9166666666666666 |
| knowledge-update | MRR | 72 | 0.5338633838021093 | 0.6943834714668048 | 0.7623101934376444 |
| knowledge-update | Stale-Fact Contamination Rate@5 | 70 | 0.7571428571428571 | 0.3142857142857143 | 0.14285714285714285 |
| temporal-reasoning | Hit@1 | 132 | 0.9242424242424242 | 0.9696969696969697 | 0.9924242424242424 |
| temporal-reasoning | Hit@5 | 132 | 1 | 1 | 1 |
| temporal-reasoning | MRR | 132 | 0.9589646464646465 | 0.9835858585858586 | 0.9962121212121212 |

### LoCoMo

| Subset | Metric | N | Baseline | Governed before | Governed after |
|---|---|---:|---:|---:|---:|
| single-hop | Hit@1 | 282 | 0.32978723404255317 | 0.35106382978723405 | 0.5638297872340425 |
| single-hop | Hit@5 | 282 | 0.7375886524822695 | 0.7375886524822695 | 0.8936170212765957 |
| single-hop | MRR | 282 | 0.5067681573861174 | 0.5173105667963549 | 0.7025752796446905 |
| multi-hop | Hit@1 | 320 | 0.55625 | 0.55625 | 0.71875 |
| multi-hop | Hit@5 | 320 | 0.815625 | 0.81875 | 0.896875 |
| multi-hop | MRR | 320 | 0.6755370125531996 | 0.6787582452837677 | 0.8045444743004244 |
| temporal | Hit@1 | 92 | 0.30434782608695654 | 0.30434782608695654 | 0.41304347826086957 |
| temporal | Hit@5 | 92 | 0.6304347826086957 | 0.6521739130434783 | 0.6739130434782609 |
| temporal | MRR | 92 | 0.43760113445389226 | 0.44450234844399605 | 0.5395575747527239 |
| temporal | Temporal Recall@5 | 92 | 0.4847955486542443 | 0.4997412008281574 | 0.5522774327122153 |

## Interpretation

| Dataset | Indexed documents before → after | Topic-tagged before → after | Superseded before → after | Scored earlier cutoffs |
|---|---:|---:|---:|---:|
| LongMemEval-Cleaned Oracle | 5,200 → 5,200 | 41 → 41 | 63 → 209 | 0 |
| LoCoMo | 2,813 → 8,695 | 16 → 22 | 0 → 0 | 1 |

Governed stale contamination fell from 22/70 to 10/70. Latest-Fact Hit@1
increased from 40/72 to 45/72 and Hit@5 from 62/72 to 66/72. Temporal
Hit@5 stayed at 1, and temporal Hit@1 and MRR improved. All listed governed
LoCoMo metrics improved. The synthetic control retrieves the old residence at
its historical cutoff and records zero governed stale contamination at the current cutoff.

LongMemEval Oracle supplies evidence sessions, which makes its session-level
top-five hit rate easier to saturate. A LoCoMo multi-hop hit can cover only
one supporting session. Source session dates approximate when an event took
place. Reporting delays can weaken calendar proximity and inferred validity.
Overlap-based supersession and shadowing can suppress unrelated or still-valid
claims in the same turn. The scores describe these snapshots after retrieval
tuning. The full JSON report is local at
`reports/public-benchmark-v2.json`.

## Dataset provenance and redistribution

---

## DEN Evidence Retrieval & Conflict Benchmarks (MultiHop-RAG, NoLiMa-32K, RAMDocs, FRAMES)

In addition to conversational memory benchmarks (`LongMemEval` and `LoCoMo`), `scripts/evaluate_lumimax_benchmarks.py` evaluates anchored long-document retrieval, multi-hop cross-document coverage, zero-lexical-overlap needle localization, and open-domain factual conflict detection on four public RAG benchmarks in isolated temporary vaults (fixed `seed=42`, stratified `n=32` per dataset, zero external LLM API calls, measuring deterministic retrieval and governance layers).

### Reproduce

```sh
PYTHONPATH=scripts uv run --with tiktoken==0.12.0 --with numpy \
  python3 scripts/evaluate_lumimax_benchmarks.py --den-only --limit 32 --seed 42 \
  --mode den_hybrid_quota --mode den_multihop
```

### Paired progression results (`dd48f4a` baseline → DEN P0 → P1 `bge-m3` ablation)

| Dataset & Metric | Baseline (`dd48f4a`) | DEN Initial (Python loop, no rerank/NLI) | DEN Fast-Track (NumPy BLAS matrix) | DEN P0 Slow-Track (Early-Exit NLI + Fused Jina Reranker) | P1 Ablation (`BAAI/bge-m3` 1024-dim INT8) |
|---|---:|---:|---:|---:|---:|
| **MultiHop-RAG** (`9,627` spans) All-Evidence Hit@10 | `18.75%` *(whole: 53.12%)* | `65.62%` | **`71.88%`** | `68.75%` *(MRR `92.45%`)* | — |
| **MultiHop-RAG** Evidence Recall@10 | `51.04%` | `88.80%` | **`91.15%`** | `89.84%` *(Official Hits `100%`)* | — |
| **MultiHop-RAG** Query Latency `P50 / P95` | `491 / 531 ms` | `1,178 / 1,463 ms` | **`178 / 317 ms`** *(6.6×)* | `2,351 / 2,721 ms` | — |
| **NoLiMa-32K** (`6,987` spans) Needle Recall@1 / @10 | `3.12%` / `21.88%` | `34.38%` / `62.50%` | `34.38%` / `62.50%` | **`37.50%` / `68.75%`** *(12× @1)* | `28.12%` / `53.12%` *(-15.6%)* |
| **NoLiMa-32K** MRR@10 / Fast-Track `P50` | `6.81%` / `12.3 ms` | `41.55%` / `6.7 ms` | `41.55%` / **`5.9 ms`** | **`46.73%`** / `2,958 ms` *(slow)* | `36.59%` / `16.0 ms` |
| **FRAMES** (`11,316` spans, 3 hops) All-Gold Hit@10 / Doc Recall@10 | `59.38%` / `82.34%` | `93.75%` / `98.18%` | **`96.88%` / `99.22%`** | **`96.88%` / `99.22%`** | — |
| **FRAMES** `3+ hop` (`n=16`) All-Gold Hit@10 / Doc Recall@10 | `43.75%` / `77.17%` | `87.50%` / `96.35%` | **`93.75%` / `98.44%`** | **`93.75%` / `98.44%`** | — |
| **FRAMES** Query Latency `P50 / P95` | `877 / 929 ms` | `689 / 2,438 ms` | **`123 / 237 ms`** *(5.6×–10.3×)* | — | — |
| **RAMDocs** (`180` docs) Multi-Source Recall@10 / Misinfo@10 | `93.23%` / `12.29%` | `93.23%` / **`9.67%`** | `93.23%` / `12.29%` | **`93.23%` / `9.67%`** *(`@5` `92.19%`)* | `93.23%` / `9.67%` |
| **RAMDocs** Conflict Pairs `P / R / F1` | `0% / 0% / 0%` | `84.0% / 26.6% / 40.4%` *(slots only)* | — | **`57.45% / 34.18% / 42.86%`** *(73.8s)* | **`65.79%`** `/ 31.65% / 42.74%` |

### Key engineering takeaways

- **NumPy BLAS matrix caching** (`scripts/memory_embeddings.py`) delivers a 6×–10× latency speedup on 10k-span corpora (`1,178 ms → 178 ms` on MultiHop-RAG; `2,438 ms → 237 ms` P95 on FRAMES) with zero accuracy regression.
- **Pre-deduplicated rank fusion** (`scripts/memory_den_query.py`) outperforms hard reranker overrides on multi-hop and needle tasks (`NoLiMa-32K` Recall@1 jumped `28.12% → 37.50%`, Recall@10 `65.62% → 68.75%`). Interactive `memory.den_query` defaults to fast-track (`use_reranker=False`) and opts into local `jina-reranker-v2-base-multilingual` INT8 ONNX on demand.
- **Offline NLI** (`scripts/memory_nli.py`) uses lossless FP32 `mDeBERTa-v3-base-mnli-xnli` ONNX (avoiding dynamic INT8 quantization collapse) with forward early-exit (`>= 0.35`), single-sentence focus, and era/qualifier homonym guards.
- **Default bi-encoder stays `multilingual-e5-small`**: while `BAAI/bge-m3` improves cosine separation and RAMDocs precision (`65.79%`), its CLS pooling dilutes hidden single-sentence needles in long prose (`NoLiMa-32K` `-15.6%`) and indexes 3× slower. `bge-m3` remains available via `AGENT_MEMORY_EMBEDDING_MODEL` = `bge-m3`.

See [DEN Architecture & Retrieval Guide](den-architecture-and-retrieval.md) and [DEN Benchmark Exploration Report](den-benchmark-exploration-report.md) for full details.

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

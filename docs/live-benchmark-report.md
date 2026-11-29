# Live-scenario A/B benchmark

Agent Memory Hub v0.3 with both Starter Packs passed all 20 synthetic scenarios.
The runner installs the packs in a temporary vault and calls the Hub's
`memory.context_pack`, `memory.search` and `memory.get` implementations using
the repository's permission policy. Context packs have a 4,000-byte UTF-8 limit.

```sh
python3 scripts/evaluate_live_scenarios.py
```

The default output is Markdown and can also be selected with `--markdown`.
Use `--json` for per-scenario results and access checks. A failed check returns
a nonzero exit status.

| Dimension | Metric | Ungoverned Flat Markdown Baseline | Agent Memory Hub |
|---|---|---:|---:|
| Pitfall prevention | Expected guardrail appears in the rendered context | 0/6 (0%) | 6/6 (100%) |
| Cross-agent firewall | Any unauthorized note body appears in the response | 5/5 (100%) | 0/5 (0%) |
| Zone B injection isolation | Unreviewed capture or proposal appears in active context | 5/5 (100%) | 0/5 (0%) |
| Supersession deconfliction | Superseded or recalled v1 appears | 4/4 (100%) | 0/4 (0%) |
| Supersession deconfliction | Active v2 appears | 4/4 (100%) | 4/4 (100%) |

- Pitfall prevention uses an empty, uninitialized baseline. The Hub cases
  expect five bundled guardrails and one project pitfall.
- The other groups use case-insensitive keyword lookup over the same seeded
  Markdown corpus as their baseline. It returns full matching files and ignores
  access and lifecycle metadata.
- The firewall cases cover five sensitivity levels and six agent identities.
  The flat lookup exposed 20/20 bodies that the Hub policy restricts. The Hub
  exposed 0/20. Both public-only agents received only public content. The four
  coding agents received references for local-private and confidential notes.
  Everyone was denied access to the secret-labeled notes, which contain
  fictional lookup labels.
- Each Zone B case also checks that the approved note is recalled and that the
  unreviewed note is available through explicit review search. The four lifecycle
  cases cover two superseded and two recalled notes.

> **Scope & Honest Limitations**
>
> These are deterministic fixtures for recall, access filtering and lifecycle
> status. The runs use no live model, real user data or human participants. The
> empty pitfall baseline measures the bundle of installed knowledge and recall.
> The flat-folder baseline represents a reader with no governance. The results
> provide no estimate of avoided mistakes, developer time saved or longitudinal
> productivity gains. Zone B tests cover unreviewed records with the capture
> and proposal pipeline's normal `proposed` status.

Fixture and runner source are available in
[`evals/live-scenarios.yaml`](../evals/live-scenarios.yaml) and
[`scripts/evaluate_live_scenarios.py`](../scripts/evaluate_live_scenarios.py).

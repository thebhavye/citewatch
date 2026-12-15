# Citewatch — is what your firm wrote still the law?

A French tax firm's files are full of CGI citations: client memos, opinion letters, engagement-letter templates,
each quoting article numbers and the figures they set (a cap, a threshold, a rate). Two things go wrong with them, and
both are about time:

1. **A paragraph about an earlier tax year must apply the law of that year.** A memo on 2017 income that quotes the
   2016 cap is wrong, and it is the most common slip there is: last year's figure, copied.
2. **A paragraph that was right goes stale.** The cap is revalued, the rate cut, the article repealed by a
   recodification. Nobody re-reads 400 memos every January to find the ones that now quote an old figure.

Citewatch keeps the whole Code général des impôts as it stood on every day since 1990 — 3,696 articles, 20,571 dated
versions, 9,951 figures with their value history — as one bitemporal graph in **SelfGraph on HydraDB**, and keeps the
firm's documents in the same graph. For every citation it answers two questions, each with the path and the source:

- **Was it right on the date it applies to?** The paragraph's date is read from the text (a date it states, a tax
  year — income of year N is read under the finance law for N+1, as French practice does — else the document date).
- **Is it still right today?** If not: since when, what it became, and which version changed it.

And the reverse, which is what a partner actually asks the morning a finance law is published:
**"article 197 just changed — which of our documents does that touch?"**

## What you see

`make app` → <http://127.0.0.1:8000>

![The start page](docs/home.png)

![The demo library through time: drag the date and see which files need correcting](docs/timeline.png)

![The library review: 10 documents, 4 citations wrong when written, 5 out of date today](docs/library.png)

![A checked memo: each figure judged at the date its paragraph applies to](docs/check.png)

More: [client letters](docs/letters.png), [article history](docs/history.png).

| Tab | What it does |
|---|---|
| **Library review** | Every document, ranked by what needs attention: *wrong when written*, *out of date today*, *still correct*. Open one: each citation with the paragraph highlighted, the figure, the law on the paragraph's date, the law today, the date and version that changed it, links to both Legifrance versions, and an "other documents citing this article" walk. *What changed since D* lists every cited article with a new version or a repeal, and the documents it touches; *Already voted, not yet in force* does the same for the versions the code already holds with a later start date, so a template can be fixed before the day it goes wrong. *Add a document* checks and files a new memo (~5 s); withdrawing it (`sources.retire`) retires its citations with it. *Export review* prints the review for the client file. |
| Client letters | One editable draft per affected document: each figure to fix, the right value and its source. |
| Ask the law | A question answered from the law in force on a date, each sentence cited `[n]` to a version, then the answer's own figures re-checked against the graph. |
| Check a document | Paste a text or open a .docx: wrong figures are corrected in place, with the article that proves it. |
| Article history | An article's version timeline and every figure's value history, with the sentence that states it. |

The demo library (`python asof/demo_library.py`) is a fictional firm with real law: ten memos and templates, every
article and figure as the official text stated it, four realistic mistakes planted on purpose. What Citewatch finds in it:

| Document | Verdict | Why |
|---|---|---|
| Template — VAT engagement letter, 2026-10-05 | wrong when written | cites art. 278, repealed on 2026-09-01 by the VAT recodification |
| Note — professional expenses, 2017 income | wrong when written | 12 183 € is the 2016-income cap; 2017 income is taxed with 12 305 € |
| Note — donations and family quotient, 2024 income | wrong when written | 1 678 € is the 2022-income family-quotient cap; 2024 income is taxed with 1 791 € (its 1 000 € donation limit was right, and is 2 000 € today) |
| Consultation — farm losses, 2014 income | wrong when written | 107 718 € is a later year's threshold; for 2014 income it was 107 610 € |
| Note — family quotient, 2014 income | out of date today | 1 508 € was right; it became 1 510 € on 2016-01-01, and is 1 807 € today |
| Note — corporate tax, FY 2021 | out of date today | 26,5 % was right for 2021; 25 % since 2022-01-01 |
| Consultation — donations, 2017 | out of date today | 531 € was right; it became 537 € on 2019-06-08, and is 2 000 € today |
| Letter — non-resident withholding, 2021 | out of date today | 15 018 € was right; 17 122 € today |
| Template — business-tax (CET) cap, 2026 | still correct, change voted | 1,531 % is right today; the graph already holds the voted versions: 1,438 % from 2028-01-01, 1,344 % from 2029-01-01 |
| Template — home-employment credit, 2025 | still correct | 50 %, 12 000 €, +1 500 € |

## How the graph does it

| Need | SelfGraph feature |
|---|---|
| Which version of an article governed on a date | `Article -IN_FORCE-> Version`, one fact per Legifrance version with `event_time` = its start; `max_count: 1` + `contradiction="supersede"` retires the previous one at that date; `neighbors(..., as_of=date)` reads the one in force |
| What a figure was on a date, and its whole history | `Article -HAS_PARAMETER-> Parameter -HAS_VALUE-> Value`, superseded the same way; `relations.list(include_invalidated=True)` gives the history, `relations.evidence` the sentence that states each value |
| What the firm wrote | each document is a source: `insert.text(text, source_id="doc:…", event_time=doc date, replace_source=True, facts=…)`, so a revised memo retires the citations it dropped |
| What each document relies on | `Document -CITES-> Article`, with the paragraph as evidence and the verdict, governing date and figures as properties |
| The whole library in one read | `Library -HOLDS-> Document -CITES-> Article`: `neighbors(library, depth=2)` (0.1 s) |
| Impact of a change | `neighbors(article, direction="in", types=["CITES"])` — every document that cites it (0.3 s) |
| Changes already voted | facts with a future `event_time` stay scheduled; `relations.list(include_invalidated=True, valid_from=…, valid_to=…)` returns the whole chain, past and voted |
| Answers that cite their sources | retrieval returns version ids; `check_citations` on the generated answer; the checker re-reads each quoted figure as of the date |

Everything is in `asof/`: `library.py` (documents, verdicts, impact), `checker.py` (citations and figures as of a date),
`graph_retriever.py` (retrieval for questions), `params.py` (figure extraction and the schema), `load.py` (loading the
code), `app.py` + `static/index.html` (the app).

## Benchmark: does the graph retrieve the right law for the date?

Public benchmark: **FiscalQA Pro**, R3 temporal-reasoning set (rosecymbler/fiscal-fr-bench, data CC-BY-4.0) — the
frozen 209 questions the benchmark itself designates for its headline experiment, scored with its own
`score_nuggets.py`. Same corpus, same LLM (`gemini-3.5-flash-lite`), same 5-article context budget in every
condition; the date comes from the question text, never from the gold labels.

| Condition | Strict accuracy | Gold version in context | Cost / question | Latency p50 |
|---|---|---|---|---|
| LLM alone | 0.5 % | – | $0.0003 | 0.7 s |
| Vector RAG over today's text | 0.5 % | 0 % | $0.0016 | 1.4 s |
| Vector RAG over every version | 24.4 % | 10.0 % | $0.0017 | 1.4 s |
| Vector RAG filtered to the question's date | 71.3 % | 63.2 % | $0.0016 | 1.7 s |
| **Citewatch graph** | **97.6 %** [95 % CI 96.2–99.5] | **97.6 %** | **$0.0017** | 3.4 s |
| Gold version handed to the model (ceiling) | 99.5 % | 100 % | $0.0006 | 0.8 s |

What this does and does not show:

- Citewatch beats the strongest vector-RAG baseline by 26 points at the same cost per question.
- It **matches, not beats,** the benchmark paper's own end-to-end retriever (98.3 %, pooled over 11 models; not
  released, so we could not run it). Our baselines land where the paper's do (static RAG 0.5 % vs 2.7 %; gold-version
  ceiling 99.5 % vs 99.1 %).
- FiscalQA Pro ships one frozen evaluation set, not a train/test split. Nothing was trained on it.
- The 97.6 % configuration (`graph`) was fixed before any miss was read. The five misses all lacked the gold version in
  context; four were article 156 farm-loss thresholds. The parameter index was built after reading them, so its
  score is reported separately, post hoc. It did not help: the gold version reached the context for 96.7 % of
  questions with parameter hits interleaved and 96.2 % with them first, against 97.6 % without the index (same 209
  questions, `python asof/retrieval_eval.py --variants "params:off,full,params:first"`, no LLM). The headline and
  the app keep it off.

The saved output behind these numbers is in [evidence/](evidence/). Every number reruns with `make eval` (retrieval scores are free; the six LLM conditions cost $1.56 in total at the measured per-question costs).

## What we found by building it — and fixed

Building a real product on SelfGraph surfaced limits; each is either fixed in Citewatch or reported upstream with a repro:

| Found while… | Problem | Where it stands |
|---|---|---|
| merging duplicate article entities | `entities.merge` deletes the absorbed entity's *retired* relations, so as-of reads lose history | hydra-db/selfgraph#1548 |
| checking a memo's figures | `check_citations` splits French space-grouped numbers (`1 500 €`) | hydra-db/selfgraph#1549 |
| checking French answers | `check_citations` requires French function words and elisions as evidence | hydra-db/selfgraph#1550 |
| listing namespaces on a 50k-entity store | `namespaces()` still times out after #1446 | hydra-db/selfgraph#1554 |
| reading an article's version chain | every read without `as_of` loads every *scheduled* version in the namespace — the CGI holds ~750 laws already voted for 2027–2031 — so a 12-row `relations.list` took 7 s | hydra-db/selfgraph#1575; Citewatch caches the schedule between writes (`graph.py`): 7 s → 0.02 s |
| replacing a source | HydraDB scans the whole label for `prop IN $list` with more than 3 values | worked around in `graph.py` (split into groups of 3) |
| listing documents by type | `entities.list(type=…)` scans every entity (> 60 s at 50k) | designed around: the `Library -HOLDS->` hub is one indexed read |
| testing the checker on real memos | "revenus de N" is taxed under the law of N+1; reading it at 31 Dec N marked wrong memos correct | fixed in `Checker.governing_date` (income-tax articles 1 A–204) |

## Limits that remain

- The governing date is a rule, not legal judgment: a paragraph that states no date or year is read at the document
  date. Each verdict shows the date it used and why, so the reader can disagree.
- 9,951 figures carry a value history; a figure no parameter names is matched by its sentence in the text, which can
  miss a heavily reworded article (the verdict then says the figure is not in the text, and links the version).
- The corpus is the benchmark's Legifrance snapshot; a production deployment would follow the LEGI feed and re-run
  the library check on each new version, which the impact view already supports.
- Citewatch is a research aid, not legal advice: every verdict links the official version to read.

## Run it

```
pip install -r requirements.txt
git clone https://github.com/rosecymbler/fiscal-fr-bench data/fiscal-fr-bench
git -C data/fiscal-fr-bench checkout 6ca3807d46926f6f5b355d2d435b4baa05300bdf
make up        # HydraDB in Docker
make load      # the CGI's version history and figures into the graph (namespace cgi4, ~35 min)
make index     # chunk index + parameter index (local embedder, no API)
python asof/demo_library.py   # file the demo library (dated sources + CITES facts)
make app       # http://127.0.0.1:8000
make eval      # every benchmark number in this README
```

Needs Python 3.12, Docker, and a `GEMINI_API_KEY` in `.env` (only for answers and `make eval`; the library check
uses no LLM).

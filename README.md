# Citewatch

**Review a tax memo before it goes out.** Drop in the document. Citewatch checks every French tax figure against the law
on the date it applies to, and gives you a Word file back with each mistake corrected as a tracked change, and the law
that proves it in the margin.

![A memo under review: two corrections, one question, one figure that has changed since](docs/review.png)

## The problem

French tax caps, rates and thresholds change almost every year, and memos get copied. Two things go wrong:

1. **The wrong year's figure.** A memo on 2024 income must use the 2025 finance law. Last year's cap, copied over, is wrong.
2. **A right figure that has gone stale.** The cap was right when the memo was written. Then someone reuses the memo.

Nobody rechecks 400 old memos by hand when a finance law passes. Citewatch does.

## Try it in a minute

`make app`, then open <http://127.0.0.1:8000>. You need no documents and no legal knowledge: the Review page has ready-made
Word files to open or download, and a sentence to edit and check. <http://127.0.0.1:8000/#demo> opens the worked example,
a memo to Ms Petit on her 2024 income:

| In the memo | What Citewatch says | Why |
|---|---|---|
| €14,171 | **Correction:** €14,426 | 2024 income is taxed under the 2025 finance law. €14,171 was the cap a year earlier |
| €1,678 | **Correction:** €1,791 | The same slip, two years back |
| 45% | **Check this** | Article 1729 has never stated 45%. It states 40% and 80%. Citewatch asks instead of guessing |
| €1,000 | **Changed since:** €2,000 | Right for this memo. One click updates it if you use the text again |
| five others | verified | |

## What you get

**Review.** One document or a whole folder, in English or French: Word, PDF, OpenDocument, RTF, a web page or plain text.
- Each finding sits beside the sentence it is about: the correction, what the rule is in plain words, every value the
  figure has held, the sentence of the law in French with an English translation, and the official link.
- Accept or reject each one. The Word file holds real tracked changes and margin comments, so you can do the same in Word.
- **Update it:** a figure that has changed since is brought to today's law, as a tracked change.
- Footnotes are read where their mark stands, because that is where lawyers put citations. Styles, tables and earlier
  tracked changes stay as they were.
- It knows a report from a claim. A figure a bill would set is counted as proposed and not checked, and in "raised from
  €38,120 to €42,500" the old figure is left alone. Two published law firm documents taught it that.
- It never guesses. A figure is corrected only when the graph ties it to one parameter, or to the same sentence of the law
  in another version. Anything else is a comment.

**Documents.** Keep what you reviewed. The list says what was wrong when written, what has gone out of date, and which
changes already voted will break a document next. Pick a future date to see the list as it will be. Draft the letter to the
client. Each browser has a workspace of its own, apart from the example firm.

![The documents, grouped by what they need](docs/documents.png)

**The law.** Ask what the code said on any date, or see every figure an article has set and the day it changed.

**What leaves the machine:** the review makes no AI call on your document. Only sentences of the published law are sent to a
model, to translate them, and a translation whose figures differ from the French is thrown away. "The law" page sends the
question you type.

## The demo firm

`python asof/demo_library.py` files ten documents of an invented firm. The law and every figure are real, except four
mistakes planted on purpose. Citewatch finds all four, and the four figures that have gone out of date since:

| Document | Finding | Why |
|---|---|---|
| Template: VAT engagement letter, 2026-10-05 | wrong when written | cites article 278, repealed on 2026-09-01 by the VAT recodification |
| Note on employment expenses, 2017 income | wrong when written | €12,183 is the 2016-income cap; 2017 income is taxed with €12,305 |
| Note on donations and the family quotient, 2024 income | wrong when written | €1,678 is the 2022-income cap; 2024 income is taxed with €1,791 |
| Advice on farm losses, 2014 income | wrong when written | €107,718 is a later year's threshold; for 2014 income it was €107,610 |
| Note on the family quotient, 2014 income | out of date today | €1,508 became €1,510 on 2016-01-01, and is €1,807 today |
| Note on corporate income tax, 2021 | out of date today | 26.5% was right for 2021; 25% since 2022-01-01 |
| Advice on charitable donations, 2017 | out of date today | €531 became €537 on 2019-06-08, and is €2,000 today |
| Letter on non-resident withholding tax, 2021 | out of date today | €15,018 was right; €17,122 today |
| Template: cap on local business tax, 2026 | right, change voted | 1.531% today; the graph already holds 1.438% from 2028-01-01 and 1.344% from 2029-01-01 |
| Template: tax credit for home help, 2025 | right | 50%, €12,000, plus €1,500 per child |

## How the graph does it

| Need | SelfGraph feature |
|---|---|
| Which version of an article governed on a date | `Article -IN_FORCE-> Version`, one fact per Legifrance version with `event_time` = its start; `max_count: 1` + `contradiction="supersede"` retires the previous one at that date; `neighbors(..., as_of=date)` reads the one in force |
| What a figure was on a date, and its whole history | `Article -HAS_PARAMETER-> Parameter -HAS_VALUE-> Value`, superseded the same way; `relations.list(include_invalidated=True)` gives the history, `relations.evidence` the sentence that states each value |
| What the firm wrote | each document is a source: `insert.text(text, source_id="doc:…", event_time=doc date, replace_source=True, facts=…)`, so a revised memo retires the citations it dropped |
| What each document relies on | `Document -CITES-> Article`, with the paragraph as evidence and the verdict, governing date and figures as properties |
| The whole library in one read | `Library -HOLDS-> Document -CITES-> Article`: `neighbors(library, depth=2)` (0.1 s). Each visitor has a `Library` node of their own |
| Impact of a change | `neighbors(article, direction="in", types=["CITES"])` — every document that cites it (0.3 s) |
| Changes already voted | facts with a future `event_time` stay scheduled; `relations.list(include_invalidated=True, valid_from=…, valid_to=…)` returns the whole chain, past and voted |
| Answers that cite their sources | retrieval returns version ids; `check_citations` on the generated answer; the checker re-reads each quoted figure as of the date |

Everything is in `asof/`: `library.py` (documents, verdicts, impact), `checker.py` (citations and figures as of a date),
`wording.py` (English and French documents), `translate.py` (the law in English, checked figure by figure), `formats.py` (PDF, OpenDocument, RTF, web pages, text),
`graph_retriever.py` (retrieval for questions), `params.py` (figure extraction and the schema), `load.py` (loading the
code), `redline.py` (the Word file with its tracked changes and comments), `app.py` + `static/index.html` (the app).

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
| **Citewatch graph** | **97.6 %** | **97.6 %** | **$0.0017** | 3.4 s |
| Gold version handed to the model (ceiling) | 99.5 % | 100 % | $0.0006 | 0.8 s |

**Could a stronger model do this without the graph?** The benchmark's authors ran GPT-5.5 on the same 209 questions: 12.0 %
from memory, 8.1 % with retrieval over today's text, and 99.5 % with the version in force on the date. The model is not what
is missing, the right version is. (Their figures, from `stats_clustered_report.md` in the benchmark. The questions were
selected because models failed them from memory, and GPT-5.5 ran without reasoning or web search.)

What this does and does not show:

- Citewatch beats the strongest vector-RAG baseline by 26 points at about the same cost per question, and is slower
  (3.4 s against 1.7 s at the median). Question by question, it is right on 56 that the baseline gets wrong, and wrong
  on 1 that the baseline gets right.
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
| reading an article's version chain | every read without `as_of` loads every *scheduled* version in the namespace — the CGI holds ~750 laws already voted for 2027–2031 — so a 12-row `relations.list` took 7 s | hydra-db/selfgraph#1575, fixed upstream in our hydra-db/selfgraph#1591 (merged); `graph.py` does the same for the pinned version: 7 s → 0.02 s |
| replacing a source | HydraDB scans the whole label for `prop IN $list` with more than 3 values | worked around in `graph.py` (split into groups of 3) |
| listing documents by type | `entities.list(type=…)` scans every entity (> 60 s at 50k) | designed around: the `Library -HOLDS->` hub is one indexed read |
| testing the checker on real memos | "revenus de N" is taxed under the law of N+1; reading it at 31 Dec N marked wrong memos correct | fixed in `Checker.governing_date` (income-tax articles 1 A–204) |

## Limits that remain

- A .docx comes back as your own file. The other formats come back as a new Word file with the same paragraphs, without
  their layout. Old .doc files and scanned PDFs do not open, and the app says so. In a PDF, a footnote is read at the foot of
  its page, so a figure in the text may not be tied to a citation in a note.
- Headers are not read in Word files.
- English memos are matched to the French text through a glossary of tax terms. A paragraph it cannot place is asked
  about, not corrected.
- A workspace is tied to a browser cookie. There are no accounts yet, so a firm would run its own copy.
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

"""Shared pieces: data loading, date parsing, context building, generation, output.

The context window and prompt are copied from FiscalQA Pro's scripts/run_conditions.py (MIT),
so every condition feeds the generator the same prompt format and per-article budget.
Only retrieval differs between conditions.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("FQ_DATA", ROOT / "data"))
BENCH_REPO = DATA / "fiscal-fr-bench"
BENCH = BENCH_REPO / "data" / "benchmark"
CORPUS = BENCH_REPO / "data" / "articles_cgi_versioned.parquet"
WORK = Path(os.environ.get("FQ_WORK", ROOT / "work"))
WORK.mkdir(parents=True, exist_ok=True)
CGI = "LEGITEXT000006069577"


# --- data ------------------------------------------------------------------
def load_questions() -> list[dict]:
    """The 209 scored R3 questions (the benchmark's frozen evaluation set)."""
    scored = set((BENCH / "scored209_qids.txt").read_text().split())
    qs = json.load(open(BENCH / "questions.json", encoding="utf-8"))
    return [q for q in qs if q.get("qid") in scored]


def load_corpus() -> pd.DataFrame:
    """CGI article versions that can be in force at some date: stillborn and sentinel-dated rows dropped."""
    df = pd.read_parquet(CORPUS, columns=["id", "cid", "num", "etat", "texte_clean", "date_debut", "date_fin", "code_id"])
    df = df[df.code_id == CGI]
    df = df[df.etat.str.upper() != "MODIFIE_MORT_NE"]
    df = df[(df.date_debut < pd.Timestamp("2100-01-01")) & df.texte_clean.notna()]
    df = df[df.texte_clean.str.strip() != ""]
    return df.sort_values(["cid", "date_debut", "date_fin"]).reset_index(drop=True)


def version_at(df_cid: pd.DataFrame, when: pd.Timestamp):
    """Version in force at `when`, with the harness's tie-break (latest start, then longest life)."""
    m = df_cid[(df_cid.date_debut <= when) & (df_cid.date_fin.isna() | (df_cid.date_fin >= when))]
    if m.empty:
        return None
    return m.sort_values(["date_debut", "date_fin"], ascending=[False, False]).iloc[0]


def version_current(df_cid: pd.DataFrame):
    """What a static corpus serves: the latest VIGUEUR version, else the one valid today."""
    etat = df_cid.etat.str.upper()
    v = df_cid[etat.str.startswith("VIGUEUR") & ~etat.str.startswith("VIGUEUR_DIFF")]
    if not v.empty:
        return v.sort_values("date_debut").iloc[-1]
    return version_at(df_cid, pd.Timestamp.today().normalize())


# --- the date a question asks about, read from its own text ----------------
MONTHS = {"janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6,
          "juillet": 7, "août": 8, "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11,
          "décembre": 12, "decembre": 12}
_DATE_FR = re.compile(r"\b(1er|\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(\d{4})\b", re.IGNORECASE)
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_NUM = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")


def parse_question_date(text: str) -> str | None:
    m = _DATE_FR.search(text)
    if m:
        d = 1 if m.group(1).lower() == "1er" else int(m.group(1))
        return f"{int(m.group(3)):04d}-{MONTHS[m.group(2).lower()]:02d}-{d:02d}"
    m = _DATE_ISO.search(text)
    if m:
        return m.group(0)
    m = _DATE_NUM.search(text)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return None


# --- context window (copied from run_conditions.py, MIT) ---------------------
MULTI_PER_ART = 8000
MULTI_TOTAL = 40000
WIN_CHUNK = 1500
WIN_OVERLAP = 250
_WIN_WORD = re.compile(r"[^a-z0-9]+")


def _win_toks(s):
    s = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", s).lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return set(t for t in _WIN_WORD.split(s) if len(t) > 2)


def _win_chunks(text, size=WIN_CHUNK, ov=WIN_OVERLAP):
    text = text.strip()
    if len(text) <= size:
        return [(0, text)]
    step = size - ov
    return [(i, text[i:i + size]) for i in range(0, len(text), step) if text[i:i + size].strip()]


def query_window(text, query, budget=MULTI_PER_ART):
    text = (text or "").strip()
    ch = _win_chunks(text)
    if len(ch) == 1:
        return text[:budget]
    qt = _win_toks(query or "")
    head = ch[0]
    rest = sorted(ch[1:], key=lambda c: -sum(w in qt for w in _win_toks(c[1])))
    picked, used = [head], len(head[1])
    for off, c in rest:
        if used + len(c) > budget:
            if used >= budget * 0.9:
                break
            continue
        picked.append((off, c))
        used += len(c)
    picked.sort()
    return "".join(c for _, c in picked)[:budget]


def build_context(versions, query) -> str:
    """versions: dict-like rows with num, date_debut, date_fin, texte_clean, in retrieval order."""
    blocks, used = [], 0
    for v in versions:
        body = query_window(v["texte_clean"] or "", query, MULTI_PER_ART)
        block = f"=== Article {v['num']} (en vigueur {v['date_debut']}..{v['date_fin']}) ===\n{body}"
        if used + len(block) > MULTI_TOTAL:
            break
        blocks.append(block)
        used += len(block)
    return "\n\n".join(blocks)


SYSTEM = ("Tu es un assistant juridique fiscal. Réponds de façon précise et "
          "concise à la question, en citant l'article applicable et la valeur "
          "chiffrée exacte. Si un extrait de texte légal est fourni, fonde ta "
          "réponse dessus.")


def user_prompt(prompt, context):
    if context is None:
        return prompt
    return (f"Extrait de l'article applicable :\n\"\"\"\n{context[:MULTI_TOTAL]}\n\"\"\"\n\n"
            f"Question : {prompt}")


# --- Gemini: one generator and one embedder for every condition --------------
GEN_MODEL = os.environ.get("FQ_GEN_MODEL", "gemini-3.5-flash-lite")
EMBED_MODEL = os.environ.get("FQ_EMBED_MODEL", "local:intfloat/multilingual-e5-small")
EMBED_DIM = 384 if EMBED_MODEL.startswith("local:") else 768
# USD per million tokens, for the cost column (override with FQ_GEN_PRICE / FQ_EMBED_PRICE)
GEN_PRICE = tuple(float(x) for x in os.environ.get("FQ_GEN_PRICE", "0.30,2.50").split(","))
EMBED_PRICE = float(os.environ.get("FQ_EMBED_PRICE", "0" if EMBED_MODEL.startswith("local:") else "0.15"))
_client = None


def _load_dotenv():
    """A GEMINI_API_KEY in the project's .env (git-ignored) wins over the shell's, so a key swap needs no restart."""
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip()


_load_dotenv()


def gclient():
    global _client
    if _client is None:
        from google import genai
        _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


def _retry(fn, tries=14):
    delay = 2.0
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # rate limits and transient errors
            if i == tries - 1 or "400 INVALID_ARGUMENT" in str(e):
                raise
            msg = str(e)
            wait = delay * (4 if "429" in msg or "RESOURCE_EXHAUSTED" in msg else 1)
            print(f"  retry {i + 1} in {wait:.0f}s: {msg[:120]}")
            time.sleep(wait)
            delay = min(delay * 2, 60)


def generate(prompt: str, context: str | None, model: str = GEN_MODEL) -> dict:
    """Answer one question. Returns text, token usage, cost (USD) and seconds."""
    from google.genai import types

    timing = {}

    def call():  # latency is the successful call's own time; waits after rate limits are not counted
        t = time.perf_counter()
        out = gclient().models.generate_content(
            model=model,
            contents=user_prompt(prompt, context),
            config=types.GenerateContentConfig(system_instruction=SYSTEM, temperature=0.0),
        )
        timing["secs"] = time.perf_counter() - t
        return out
    r = _retry(call)
    secs = timing["secs"]
    u = r.usage_metadata
    tin, tout = (u.prompt_token_count or 0), (u.candidates_token_count or 0)
    return {"text": r.text or "", "in_tokens": tin, "out_tokens": tout,
            "gen_cost": (tin * GEN_PRICE[0] + tout * GEN_PRICE[1]) / 1e6, "gen_seconds": secs}


_LOCAL = None


def _local_embed(texts: list[str], task: str) -> list[list[float]]:
    """A local multilingual model (no API, no quota). e5 wants "query: " / "passage: " prefixes."""
    global _LOCAL
    if _LOCAL is None:
        from sentence_transformers import SentenceTransformer
        _LOCAL = SentenceTransformer(EMBED_MODEL.split(":", 1)[1], device="cpu")
        _LOCAL.max_seq_length = 512
    prefix = "query: " if task == "RETRIEVAL_QUERY" else "passage: "
    return _LOCAL.encode([prefix + t for t in texts], batch_size=32, normalize_embeddings=True).tolist()


def embed(texts: list[str], task: str) -> list[list[float]]:
    if EMBED_MODEL.startswith("local:"):
        return _local_embed(texts, task)
    from google.genai import types

    def call():
        r = gclient().models.embed_content(model=EMBED_MODEL, contents=texts,
                                           config=types.EmbedContentConfig(task_type=task, output_dimensionality=EMBED_DIM))
        return [e.values for e in r.embeddings]
    return _retry(call)


def save_responses(rows: list[dict], name: str) -> Path:
    out = WORK / f"responses_{name}.json"
    json.dump(rows, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out

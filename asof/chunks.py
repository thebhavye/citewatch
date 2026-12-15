"""Chunking shared by the vector baselines.

Paragraph-packed chunks (about 1,500 characters) so an amendment that changes one
paragraph changes one chunk, and identical chunks across versions are embedded once.
Each chunk records every (article, version) that contains it.
"""
from __future__ import annotations

import hashlib
import re

TARGET = 1500
HARD_MAX = 2500


def split_chunks(text: str) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text or "") if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > HARD_MAX:  # very long paragraph: cut on sentence ends
            cut = p.rfind(". ", 0, TARGET) + 1 or TARGET
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if cur and len(cur) + len(p) + 1 > TARGET:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def chunk_key(num: str, text: str) -> str:
    """Article number is part of the embedded text, so the same paragraph in two articles is two chunks."""
    return hashlib.sha1(f"{num}\x00{text}".encode("utf-8")).hexdigest()


def embed_text(num: str, text: str) -> str:
    return f"Article {num} du Code général des impôts\n{text}"

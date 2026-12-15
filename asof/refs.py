"""Find references to CGI articles in legal text, French or English.

Works for both corpus text ("le déficit mentionné au I de l'article 156") and user
documents ("art. 199 undecies A du CGI"). Matching is against the set of real CGI
article numbers, longest first, so "199 undecies A" never reads as "199".
References to other codes or texts ("article 132-23 du code pénal", "article 5 de
la loi n° ...") are dropped.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# "article", "articles", "art.", "art" — then the reference list up to a clause end
_HEAD = re.compile(r"\b(?:articles?|art\.?)\s+", re.IGNORECASE)
_STOP = re.compile(r"[.;:()\n]|\s(?:qui|que|dont|lorsque|pour|sont|est|ne|sur|dans|par|which|that|where|when|for|is|are|on|in|by|with|as|at|sets|caps)\s", re.IGNORECASE)
_SPLIT = re.compile(r"\s*(?:,|\bet\b|\bà\b|\bou\b|\band\b|\bor\b|\bto\b)\s*", re.IGNORECASE)
_OTHER_TEXT = re.compile(
    r"^\s*(?:du|de la|de l'|des)\s*(?:code(?!\s+général\s+des\s+impôts)|loi|projet\s+de\s+loi|PLF|PLFSS|LF\b|décret|ordonnance|règlement|directive|"
    r"livre des procédures|traité|convention|annexe|arrêté|LPF)|"
    r"^\s*of\s++(?:the\s+)?+(?!(?:French\s+)?(?:General\s+)?Tax\s+Code|CGI\b|FTC\b)(?:[\w-]+\s+){0,3}?"
    r"(?:code|act|law|bill|decree|directive|treaty|convention|regulation|procedures?|LPF|constitution)\b", re.IGNORECASE)
# a number that carries a unit is a figure, not an article: "fixé à 1,438 %", "limitée à 200 €"
_FIGURE = re.compile(r"^\d[\d\s.,]*(?:€|%|euros?\b|EUR\b|F\b|francs?\b|p\.\s*100|pour\s+cent|per\s?cent|ans?\b|mois\b|years?\b|months?\b)", re.IGNORECASE)
# "39 decies J" is not "39 decies": what follows a number and belongs to it
_MORE = re.compile(r"^\s+(?:[A-Z]{1,2}|bis|ter|quater|quinquies|sexies|septies|octies|nonies|decies)\b(?!\s*[.'’])")
_SPAN = re.compile(r"^\s*(?:(?:,|and|or|to|et|ou|à|-|–)\s*\d+\s*)+")  # "Articles 10 to 12 of the Bill"
_NUMBER = re.compile(r"\d+(?:-\d+)?(?:\s(?:bis|ter|quater|quinquies|sexies|septies|octies|nonies|decies|undecies|duodecies|[A-Z]{1,2})\b)*")
_CGI_SUFFIX = re.compile(r"^\s*(?:(?:du|of\s+the)\s+)?(?:CGI|FTC|code\s+général\s+des\s+impôts|(?:French\s+)?(?:General\s+)?Tax\s+Code)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Ref:
    num: str          # CGI article number as Légifrance prints it, e.g. "199 undecies A"
    start: int        # offsets of the number in the text
    end: int
    explicit_cgi: bool  # the text names the CGI right after the number


class RefFinder:
    def __init__(self, nums: set[str]):
        self.nums = {self._norm(n): n for n in nums if n and not n.upper().startswith("L")}
        self.max_words = max(len(n.split()) for n in self.nums)

    @staticmethod
    def _norm(s: str) -> str:
        return " ".join(s.replace(" ", " ").split()).lower()

    def _match(self, item: str) -> str | None:
        words = item.replace(" ", " ").split()
        for k in range(min(len(words), self.max_words), 0, -1):
            hit = self.nums.get(self._norm(" ".join(words[:k])))
            if hit:
                return hit
        return None

    def find(self, text: str) -> list[Ref]:
        refs: list[Ref] = []
        for head in _HEAD.finditer(text):
            tail_start = head.end()
            stop = _STOP.search(text, tail_start, tail_start + 200)
            span_end = stop.start() if stop else min(len(text), tail_start + 200)
            span = text[tail_start:span_end]
            pos = 0
            for item in _SPLIT.split(span):
                at = span.find(item, pos)
                pos = at + len(item) if at >= 0 else pos
                if not item or not item[0].isdigit() or _FIGURE.match(text[tail_start + at:]):
                    continue
                num = self._match(item)
                if not num:  # a number the code never had: kept only when the text says it is of the tax code
                    n = _NUMBER.match(item)
                    s = tail_start + at
                    if n and _CGI_SUFFIX.match(text[s + n.end(): s + n.end() + 60]):
                        refs.append(Ref(n.group(0), s, s + n.end(), True))
                    continue
                after = text[tail_start + at + len(num): tail_start + at + len(num) + 60]
                if _MORE.match(after):
                    s = tail_start + at
                    n = _NUMBER.match(text, s)
                    if n and _CGI_SUFFIX.match(text[n.end(): n.end() + 60]):
                        refs.append(Ref(" ".join(n.group(0).split()), s, n.end(), True))
                    continue
                if _OTHER_TEXT.match(_SPAN.sub(" ", after)):
                    continue
                rest_of_item = item[len(num):]
                if _OTHER_TEXT.match(rest_of_item) or (not rest_of_item.strip() and _OTHER_TEXT.match(after)):
                    continue
                s = tail_start + at
                refs.append(Ref(num, s, s + len(num), bool(_CGI_SUFFIX.match(after))))
        return refs


if __name__ == "__main__":
    finder = RefFinder({"156", "157", "199 undecies A", "199 undecies B", "199 unvicies", "200 A", "132", "197", "5", "1599 quinquies"})
    for t in ["les articles 199 undecies A, 199 undecies B et 199 unvicies ne peuvent",
              "l'article 132-23 du code pénal relatifs",
              "mentionné au I de l'article 156 du code général des impôts",
              "selon l'art. 200 A du CGI, le taux",
              "l'article 1599 quinquies dans sa rédaction en vigueur au 31 décembre 2009",
              "l'article 157 de la loi n° 2008-776",
              "article 197 of the French Tax Code and article 5 of the Commercial Code",
              "l'article 156 du CGI fixe le taux à 1,157 % et la limite à 132 €"]:
        print([(r.num, r.explicit_cgi) for r in finder.find(t)], "<-", t)

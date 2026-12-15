"""Citewatch in Word: return the user's own .docx with each wrong figure corrected as a tracked change and the law that
proves it in a margin comment.

The file is edited in place: only the runs that hold a wrong figure are split, so styles, tables, headers, images and
earlier tracked changes stay as they were. A figure the graph can correct becomes a deletion and an insertion with the
formatting of the text it replaces, and nothing is final until the reader accepts it. A figure or an article the graph
can only question gets a comment and no change. So does one that was right for its date and has changed since.

Lawyers put the citation in a footnote and the figure in the sentence, so a note is read where its mark stands. Word
has no comments inside footnotes: a correction in one is tracked there, and its comment sits on the mark in the body.
"""
from __future__ import annotations

import copy
import io
import re
import zipfile
from datetime import datetime, timezone

from lxml import etree

from checker import Finding, paragraph
from wording import is_english, restyle

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WML = "application/vnd.openxmlformats-officedocument.wordprocessingml"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
AUTHOR = "Citewatch"
LEGIFRANCE = "https://www.legifrance.gouv.fr/codes/article_lc/{}"
MAX_XML = 60_000_000
_SAFE = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


class NotWord(ValueError):
    """The upload is not a .docx this module can read."""


def q(tag: str) -> str:
    return f"{{{W}}}{tag}"


def _runs(p) -> list:
    """The runs of one paragraph, without deleted text and without the paragraphs of a text box inside it."""
    out = []
    for r in p.iter(q("r")):
        up = r.getparent()
        while up is not None and up.tag not in (q("p"), q("del"), q("moveFrom")):
            up = up.getparent()
        if up is p:
            out.append(r)
    return out


def _text(r) -> str:
    return "".join(n.text or "" if n.tag == q("t") else "\t" if n.tag == q("tab") else "\n" if n.tag in (q("br"), q("cr"))
                   else "\u2011" if n.tag == q("noBreakHyphen") else "" for n in r)


class Word:
    """A .docx opened for checking: `text` is what the checker reads, one blank line between paragraphs.

    `spans` maps it back to the file: each stretch of text with the paragraph that holds it, where it starts in that
    paragraph, and, for the text of a footnote, the body paragraph and run that carry its mark."""

    def __init__(self, data: bytes, day: str | None = None):
        self.day = day
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            if sum(i.file_size for i in z.infolist()) > 4 * MAX_XML or z.getinfo("word/document.xml").file_size > MAX_XML:
                raise NotWord("This document is too large.")
            self.parts = {i.filename: z.read(i) for i in z.infolist()}
            self.order = [i.filename for i in z.infolist()]
            self.doc = etree.fromstring(self.parts["word/document.xml"], _SAFE)
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError, RuntimeError) as exc:
            raise NotWord("This is not a .docx file.") from exc
        self.notes, held = {}, {}
        for kind in ("footnote", "endnote"):
            name = f"word/{kind}s.xml"
            if name in self.parts:
                self.notes[name] = etree.fromstring(self.parts[name], _SAFE)
                held.update({(kind, n.get(q("id"))): n for n in self.notes[name].iter(q(kind)) if n.get(q("type")) is None})
        self.spans, self.text, row = [], "", None
        for p in self.doc.iter(q("p")):
            if not "".join(_text(r) for r in _runs(p)).strip():
                continue
            here = next(p.iterancestors(q("tr")), None)  # the cells of a row speak of one thing: one paragraph
            self.text += "" if not self.text else "\n" if here is not None and here is row else "\n\n"
            row, at = here, 0
            for r in _runs(p):
                self._add(p, at, _text(r), None)
                at += len(_text(r))
                for kind in ("footnote", "endnote"):
                    for mark in r.findall(q(f"{kind}Reference")):
                        note = held.get((kind, mark.get(q("id"))))
                        inside = [(n, "".join(_text(x) for x in _runs(n))) for n in note.iter(q("p"))] if note is not None else []
                        if any(t.strip() for _, t in inside):
                            self.text += " ["
                            for k, (n, t) in enumerate(inside):
                                self.text += " " if k else ""
                                self._add(n, 0, t, (p, r))
                            self.text += "]"
        self.now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ids = [int(v) for v in self.doc.xpath("//w:ins/@w:id | //w:del/@w:id | //w:bookmarkStart/@w:id",
                                              namespaces={"w": W}) if v.lstrip("-").isdigit()]
        self.next_id = max([0, *ids]) + 1
        self.comments: list[tuple[int, list[str]]] = []
        old = self.parts.get("word/comments.xml")
        self.comment_root = etree.fromstring(old, _SAFE) if old else etree.Element(q("comments"), nsmap={"w": W})
        held = [int(c.get(q("id"))) for c in self.comment_root.iter(q("comment")) if (c.get(q("id")) or "").isdigit()]
        self.next_comment = max([-1, *held]) + 1

    def _add(self, p, at: int, t: str, mark) -> None:
        if t:
            last = self.spans[-1] if self.spans else None
            if last and last[1] is p and last[4] is mark is None and last[2] + len(last[3]) == at and last[0] + len(last[3]) == len(self.text):
                self.spans[-1] = (*last[:3], last[3] + t, None)
            else:
                self.spans.append((len(self.text), p, at, t, mark))
            shown = re.sub(r"\n", " ", t) if mark else re.sub(r"\n{2,}", lambda m: "\n" + " " * (len(m.group()) - 1), t)
            if at and shown[0] == "\n" == self.text[-1:]:
                shown = " " + shown[1:]  # two line breaks in a row are not a new paragraph
            self.text += shown

    def spot(self, a: int, b: int):
        """Where the characters a to b of `text` stand in the file: (paragraph, start, end, footnote mark or None)."""
        return next(((p, at + a - s, at + b - s, mark) for s, p, at, t, mark in self.spans if s <= a and b <= s + len(t)), None)

    def created(self) -> str | None:
        """The day the file says it was written, from its own properties."""
        if self.day:
            return self.day
        m = re.search(rb"<dcterms:created[^>]*>(\d{4}-\d{2}-\d{2})", self.parts.get("docProps/core.xml", b""))
        return m.group(1).decode() if m else None

    # --- editing --------------------------------------------------------------------------------------
    def _split(self, p, start: int, end: int) -> list:
        """The runs that hold exactly the characters start to end of a paragraph, splitting the ones that straddle."""
        for cut in (start, end):
            at = 0
            for r in _runs(p):
                t = _text(r)
                if at < cut < at + len(t):
                    self._cut(r, cut - at)
                    break
                at += len(t)
        at, out = 0, []
        for r in _runs(p):
            n = len(_text(r))
            if n and start <= at and at + n <= end:
                out.append(r)
            at += n
        return out

    @staticmethod
    def _cut(r, k: int) -> None:
        right = etree.Element(q("r"), attrib=dict(r.attrib), nsmap=r.nsmap)
        props = r.find(q("rPr"))
        if props is not None:
            right.append(copy.deepcopy(props))
        at = 0
        for n in [n for n in r if n.tag != q("rPr")]:
            size = len(n.text or "") if n.tag == q("t") else 1 if n.tag in (q("tab"), q("br"), q("cr"), q("noBreakHyphen")) else 0
            if at >= k:
                right.append(n)
            elif at + size > k:
                rest = copy.deepcopy(n)
                rest.text, n.text = n.text[k - at:], n.text[:k - at]
                for x in (n, rest):
                    x.set(XML_SPACE, "preserve")
                right.append(rest)
            at += size
        r.addnext(right)

    def _change(self, tag: str) -> etree._Element:
        e = etree.Element(q(tag))
        for k, v in (("id", str(self.next_id)), ("author", AUTHOR), ("date", self.now)):
            e.set(q(k), v)
        self.next_id += 1
        return e

    def mark(self, p, start: int, end: int, note: list[str], new: str | None = None, sign=None) -> bool:
        """Comment on a span of a paragraph and, when new is given, replace it as a tracked change."""
        runs = self._split(p, start, end)
        if not runs:
            return False
        first, last = runs[0], runs[-1]
        tracked = any(a.tag in (q("ins"), q("moveTo")) for r in runs for a in r.iterancestors())
        if new is not None and not tracked:
            props = first.find(q("rPr"))
            for r in runs:
                gone = self._change("del")
                r.addprevious(gone)
                gone.append(r)
                for t in r.findall(q("t")):
                    t.tag = q("delText")
                    t.set(XML_SPACE, "preserve")
            ins, run = self._change("ins"), etree.Element(q("r"))
            if props is not None:
                run.append(copy.deepcopy(props))
            t = etree.SubElement(run, q("t"))
            t.text = new
            t.set(XML_SPACE, "preserve")
            ins.append(run)
            runs[-1].getparent().addnext(ins)
            first, last = runs[0].getparent(), ins
        if sign is not None:
            p, first = sign
            last = first
        first, last = self._top(first, p), self._top(last, p)
        cid = str(self.next_comment)
        self.next_comment += 1
        a, b = etree.Element(q("commentRangeStart")), etree.Element(q("commentRangeEnd"))
        a.set(q("id"), cid)
        b.set(q("id"), cid)
        ref = etree.Element(q("r"))
        etree.SubElement(ref, q("commentReference")).set(q("id"), cid)
        first.addprevious(a)
        last.addnext(b)
        b.addnext(ref)
        c = etree.SubElement(self.comment_root, q("comment"))
        for k, v in (("id", cid), ("author", AUTHOR), ("date", self.now), ("initials", "CW")):
            c.set(q(k), v)
        for line in note:
            t = etree.SubElement(etree.SubElement(etree.SubElement(c, q("p")), q("r")), q("t"))
            t.text = line
            t.set(XML_SPACE, "preserve")
        return True

    @staticmethod
    def _top(node, p):
        while node.getparent() is not p:
            node = node.getparent()
        return node

    # --- saving ---------------------------------------------------------------------------------------
    def _add_part(self) -> None:
        types = etree.fromstring(self.parts["[Content_Types].xml"], _SAFE)
        if not any(o.get("PartName") == "/word/comments.xml" for o in types):
            etree.SubElement(types, f"{{{CT}}}Override", PartName="/word/comments.xml", ContentType=f"{WML}.comments+xml")
            self.parts["[Content_Types].xml"] = _dump(types)
        path = "word/_rels/document.xml.rels"
        rels = etree.fromstring(self.parts[path], _SAFE) if path in self.parts else etree.Element(f"{{{REL}}}Relationships", nsmap={None: REL})
        if not any(r.get("Type") == f"{OFFICE}/comments" for r in rels):
            held = {r.get("Id") for r in rels}
            rid = next(f"rIdCw{n}" for n in range(1, 10_000) if f"rIdCw{n}" not in held)
            etree.SubElement(rels, f"{{{REL}}}Relationship", Id=rid, Type=f"{OFFICE}/comments", Target="comments.xml")
            self.parts[path] = _dump(rels)

    def save(self) -> bytes:
        self.parts["word/document.xml"] = _dump(self.doc)
        self.parts.update({name: _dump(root) for name, root in self.notes.items()})
        if len(self.comment_root):
            self.parts["word/comments.xml"] = _dump(self.comment_root)
            self._add_part()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name in dict.fromkeys([*self.order, *self.parts]):
                z.writestr(name, self.parts[name])
        return out.getvalue()


def _dump(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _day(iso: str) -> str:
    d = datetime.strptime(iso, "%Y-%m-%d")
    return f"{d.day} {d:%B %Y}"


def _days(text: str) -> str:
    return re.sub(r"\d{4}-\d{2}-\d{2}", lambda m: _day(m.group()), text)


def places(text: str, f: Finding, x: dict) -> list[int]:
    """Where a document writes a figure the finding is about: near its citation, in the same paragraph."""
    lo, hi = paragraph(text, f.pos)
    end = f.pos + len(f.cited_as)
    return [m.start() for m in re.finditer(r"(?<![\d,.])" + re.escape(x["quoted"]), text)
            if lo <= m.start() < hi and f.pos - 250 <= m.start() <= end + 350]


def key(f: Finding, x: dict | None = None) -> str:
    """The id of one finding in one document: where the citation stands, and the figure."""
    return f"{f.pos}:{x['quoted'] if x else ''}"


def _note(f: Finding, x: dict | None, translate=None, english: bool = False, updated: bool = False) -> list[str]:
    """The margin comment: what the law says on the date, why that date, and the version to open."""
    on = _day(f.governing_date)
    why = ("The paragraph gives no date, so the document's own date applies." if f.date_source == "document date"
           else _days(f.date_source[0].upper() + f.date_source[1:]) + ".")
    link = [f"Official text: {LEGIFRANCE.format(f.version['version_id'])}"] if f.version else []
    if f.status == "not_in_force":
        return [f"Article {f.article} of the French Tax Code was not in force on {on}.", why]

    def say(value: str) -> str:
        return restyle(x["quoted"], value, english) or value
    if x.get("later"):
        now = f"it is {say(x['later']['to'])} today" if x["later"]["to"] else "the article is no longer in force"
        if updated:
            return [f"Updated to today's law: {say(x['later']['to'])} since {_day(x['later']['on'])}. {x['quoted']} was right on {on}.",
                    "If this text now covers a later period, change the period it names too.", *link]
        return [f"Right on {on}. Changed since: {now}.", f"It changed on {_day(x['later']['on'])}. Update it if you use this text again.", why, *link]
    if x.get("replacement"):
        span = _days(x["quoted_was"].split(" from ", 1)[1]) if x.get("quoted_was") else ""
        was = "" if not span else f" {x['quoted']} was the value from {span}." if x["status"] == "outdated" else f" {x['quoted']} only applies from {span}."
        quote = []
        if x.get("evidence") and x["evidence"].get("quote"):
            said = x["evidence"]["quote"].strip()
            quote = [f"Official French text: « {said} »"]
            if told := translate(said) if translate else None:
                quote.append(f"English translation, for reference only: “{told}”")
        return [f"Article {f.article} of the French Tax Code sets {x['replacement']} on {on}, not {x['quoted']}.{was}", why, *quote, *link]
    states = ", ".join(say(v) for v in (x.get("article_states") or [])[:4])
    return [f"{x['quoted']} is not in article {f.article} of the French Tax Code on {on}." + (f" {'Among others, it' if x.get('states_more') else 'It'} states {states}." if states else ""),
            _days((x.get("diagnosis") or "Check it against the article").capitalize()) + ".", why, *link]


def redline(word: Word, findings: list[Finding], skip: set[str] = frozenset(), translate=None,
            update: set[str] = frozenset()) -> dict:
    """Write the findings into the document. Returns how many figures were corrected, how many
    spots were questioned, and how many figures were right but have changed since. `skip` holds the ids of the findings
    the reader rejected (see `key`), which leave no trace in the file; `update` the ids of the figures to bring to
    today's law, because the text will be used again."""
    edits, english = [], is_english(word.text)
    for f in findings:
        end = f.pos + len(f.cited_as)
        if f.status == "not_in_force" and key(f) not in skip and (s := word.spot(f.pos, end)):
            edits.append((*s, _note(f, None), None, "questioned"))
        for x in f.figures:
            if x["status"] in ("reported", "proposed") or x["status"] == "ok" and not x.get("later") or key(f, x) in skip:
                continue
            hits = places(word.text, f, x)
            for h in hits if x.get("replacement") else hits[:1]:
                if s := word.spot(h, h + len(x["quoted"])):
                    new, today = x.get("replacement"), (x.get("later") or {}).get("to")
                    if today and key(f, x) in update:
                        new = restyle(x["quoted"], today, english)
                    kind = "corrected" if new else "changed" if x["status"] == "ok" else "questioned"
                    edits.append((*s, _note(f, x, translate, english, bool(new)), new, kind))
    order = {id(p): i for i, (_, p, *_) in enumerate(word.spans)}
    seen, done = set(), {"corrected": 0, "questioned": 0, "changed": 0}
    for p, a, b, sign, note, new, kind in sorted(edits, key=lambda e: (order[id(e[0])], -e[1])):  # from the end, so positions hold
        if (id(p), a) in seen:
            continue
        seen.add((id(p), a))
        if word.mark(p, a, b, note, new, sign):
            done[kind] += 1
    return done


def from_text(text: str) -> bytes:
    """A plain .docx of a pasted text, so a pasted memo can be redlined like a file."""
    body = etree.Element(q("document"), nsmap={"w": W})
    b = etree.SubElement(body, q("body"))
    for i, line in enumerate(x for x in text.split("\n") if x.strip()):
        p = etree.SubElement(b, q("p"))
        pp = etree.SubElement(p, q("pPr"))
        etree.SubElement(pp, q("spacing")).set(q("after"), "200")
        r = etree.SubElement(p, q("r"))
        rp = etree.SubElement(r, q("rPr"))
        if i == 0:
            etree.SubElement(rp, q("b"))
        etree.SubElement(rp, q("sz")).set(q("val"), "28" if i == 0 else "23")
        t = etree.SubElement(r, q("t"))
        t.text = line
        t.set(XML_SPACE, "preserve")
    types = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="{CT}"><Default Extension="rels" '
             'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
             f'ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="{WML}.document.main+xml"/></Types>')
    rels = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL}"><Relationship Id="rId1" '
            f'Type="{OFFICE}/officeDocument" Target="word/document.xml"/></Relationships>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", _dump(body))
    return out.getvalue()

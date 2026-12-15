"""Any document a firm is likely to hold, read as a Word file: .docx, PDF, OpenDocument, RTF, a web page or plain text.

The format is told from the bytes, not the name. A .docx is returned untouched, so it comes back with its own styles,
tables and notes. The others hold no Word structure to keep: their paragraphs are read into a new Word file, which the
review then corrects like any other.
"""
from __future__ import annotations

import io
import re
import zipfile

from lxml import etree, html

from checker import stated_day
from redline import MAX_XML, NotWord, from_text

_SAFE = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
ODT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
PAGES = 300


def as_word(data: bytes) -> tuple[bytes, str | None]:
    """The document as a .docx, and the day it was written: the one its heading states, since a file that was exported or
    scanned carries the day of the export, else the one its format records."""
    head = data[:2048].lstrip()
    if data[:4] == b"PK\x03\x04":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            names = set(z.namelist())
            if "word/document.xml" in names:
                return data, None
            if "content.xml" in names and z.getinfo("content.xml").file_size < MAX_XML:
                paras = _odt(z.read("content.xml"))
                return _made(paras), stated_day(paras) or _odt_day(z, names)
        except (zipfile.BadZipFile, etree.XMLSyntaxError, RuntimeError) as exc:
            raise NotWord("This file is damaged and could not be opened.") from exc
        raise NotWord("This kind of file is not a text document.")
    if head[:5] == b"%PDF-":
        return _pdf(data)
    if head[:5] == b"{\\rtf":
        return _dated(_rtf(data.decode("cp1252", "replace")))
    if data[:4] == b"\xd0\xcf\x11\xe0":
        raise NotWord("This is an old .doc file. Open it in Word, save it as .docx, and drop it again.")
    if b"\x00" in data[:2048] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise NotWord("This file is not a text document. Word, PDF, OpenDocument, RTF and text files work.")
    text = _decoded(data)
    if re.match(r"\s*(?:<!doctype html|<html|<\?xml[^>]*>\s*<html)", text, re.IGNORECASE):
        paras = _html(text)
        return _made(paras), _html_day(text) or stated_day(paras)
    return _dated(_plain(text))


def _dated(paras: list[str]) -> tuple[bytes, str | None]:
    return _made(paras), stated_day(paras)


def _made(paras: list[str]) -> bytes:
    paras = [p for p in (" ".join(p.split("\n")).strip() for p in paras) if p]
    if not paras:
        raise NotWord("No text was found in this file.")
    # characters XML cannot hold would make a file Word refuses
    return from_text(re.sub(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", "", "\n".join(paras).replace("\r", "")))


def _decoded(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    return data.decode("latin-1")


def _plain(text: str) -> list[str]:
    """Paragraphs split on blank lines when the text has some, since its lines are then only wrapped, else on lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return re.split(r"\n\s*\n", text) if re.search(r"\n\s*\n", text) else text.split("\n")


def _pdf(data: bytes) -> tuple[bytes, str | None]:
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTChar, LTTextContainer, LTTextLine
    from pdfminer.pdfdocument import PDFDocument, PDFPasswordIncorrect
    from pdfminer.pdfparser import PDFParser

    def read(box) -> str:
        """The text of a box, with each raised small number, a footnote mark, set apart as \x01n\x02."""
        out = ""
        for line in (x for x in box if isinstance(x, LTTextLine)):
            full = max((c.size for c in line if isinstance(c, LTChar)), default=0)
            for c in line:
                small = isinstance(c, LTChar) and c.get_text().isdigit() and c.size < 0.8 * full
                out += f"\x01{c.get_text()}\x02" if small else c.get_text()
        return re.sub(r"\x02\s*\x01", "", out).strip()  # the digits of one mark

    try:
        info = (PDFDocument(PDFParser(io.BytesIO(data))).info or [{}])[0]
        paras, notes = [], {}
        for number, page in enumerate(  extract_pages(io.BytesIO(data), maxpages=PAGES)):
            boxes = [b for b in page if isinstance(b, LTTextContainer) and b.get_text().strip()]
            for b in boxes:  # in reading order, column by column
                text = re.sub(r"(?<=[a-zà-ÿ])-\n(?=[a-zà-ÿ])", "", read(b))  # a word cut at the line end
                if re.fullmatch(r"(?:page\s*)?\d+(?:\s*(?:/|of|sur)\s*\d+)?", text, re.IGNORECASE):
                    continue  # a page number
                text = " ".join(text.split())
                if text[0] == "\x01":  # the notes at the foot of the page, read where their marks stand
                    for n, said in re.findall(r"\x01(\d+)\x02\s*([^\x01]+)", text):
                        notes[number, n] = said.strip()
                    continue
                text = re.sub("\x01(\\d+)\x02", lambda m, n=number: f"\x01{n}.{m[1]}\x02", text)
                if paras and not re.search(r"[.:;!?)»”]$", paras[-1]) and re.match(r"[a-zà-ÿ(€\d]", text) and len(paras[-1]) > 60:
                    paras[-1] += " " + text  # a paragraph that runs over a page or a box
                else:
                    paras.append(text)
        paras = [re.sub(r"\x01(\d+)\.(\d+)\x02", lambda m: f" [{notes[int(m[1]), m[2]]}]" if (int(m[1]), m[2]) in notes else "", p)
                 for p in paras]
    except PDFPasswordIncorrect as exc:
        raise NotWord("This PDF is protected by a password. Remove it and drop the file again.") from exc
    except Exception as exc:  # noqa: BLE001  a damaged PDF fails in many ways
        raise NotWord("This PDF could not be read.") from exc
    if not paras:
        raise NotWord("This PDF is a scan: it holds pictures of pages, with no text to check.")
    day = re.match(rb"D:(\d{4})(\d{2})(\d{2})", info.get("CreationDate") or b"") if isinstance(info.get("CreationDate"), bytes) else None
    return _made(paras), stated_day(paras) or ("-".join(x.decode() for x in day.groups()) if day else None)


def _odt(xml: bytes) -> list[str]:
    root = etree.fromstring(xml, _SAFE)

    def text(e) -> str:
        out = e.text or ""
        for c in e:
            tag = c.tag if isinstance(c.tag, str) else ""
            if tag == f"{ODT}note":  # a footnote, read where its mark stands
                body = c.find(f"{ODT}note-body")
                out += f" [{' '.join(text(p).strip() for p in body)}]" if body is not None else ""
            elif tag == f"{ODT}s":
                out += " " * int(c.get(f"{ODT}c") or 1)
            elif tag in (f"{ODT}tab", f"{ODT}line-break"):
                out += " "
            elif tag != f"{ODT}tracked-changes":
                out += text(c)
            out += c.tail or ""
        return out

    inside = (f"{ODT}note", f"{ODT}tracked-changes")
    return [text(p) for p in root.iter(f"{ODT}p", f"{ODT}h") if not any(a.tag in inside for a in p.iterancestors())]


def _odt_day(z: zipfile.ZipFile, names: set[str]) -> str | None:
    m = re.search(rb"<meta:creation-date>(\d{4}-\d{2}-\d{2})", z.read("meta.xml")) if "meta.xml" in names else None
    return m.group(1).decode() if m else None


def _html_day(text: str) -> str | None:
    """The day a page says it was published."""
    m = re.search(r"(?:article:published_time|datePublished|date_published)\W{1,40}?(?:content\W{1,4})?(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else None


def _html(text: str) -> list[str]:
    root = html.fromstring(text.encode("utf-8"), parser=html.HTMLParser(encoding="utf-8", no_network=True))
    for e in root.xpath("//script|//style|//nav|//head"):
        e.drop_tree()
    blocks = root.xpath("//p|//li|//h1|//h2|//h3|//h4|//td|//th|//blockquote[not(p)]")
    return [" ".join(b.text_content().split()) for b in blocks] or _plain(root.text_content())


def _rtf(text: str) -> list[str]:
    """The text of an RTF file: control words dropped, escaped characters decoded, hidden groups skipped."""
    skip = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "headerl", "headerr", "footerl", "footerr",
            "listtable", "listoverridetable", "themedata", "datastore", "generator", "rsidtbl", "latentstyles", "xmlnstbl"}
    out, stack, hidden, after, eat = [], [], False, 1, 0
    for m in re.finditer(r"\\([a-z]{1,32})(-?\d{1,10})?[ ]?|\\'([0-9a-f]{2})|\\([^a-z])|([{}])|[\r\n]+|(.)", text, re.IGNORECASE | re.DOTALL):
        word, num, hexa, sign, brace, char = m.groups()
        if brace == "{":
            stack.append((hidden, after))
        elif brace == "}":
            hidden, after = stack.pop() if stack else (False, 1)
        elif sign == "*" or word in skip:
            hidden = True
        elif hidden:
            continue
        elif word == "uc":
            after = int(num or 1)
        elif word == "u":
            n = int(num or 63)
            out.append(chr(n + 65536 if n < 0 else n))
            eat = after
        elif word in ("par", "line", "cell", "row", "sect", "page"):
            out.append("\n")
        elif word == "tab":
            out.append(" ")
        elif eat and (hexa or char):
            eat -= 1
        elif hexa:
            out.append(bytes([int(hexa, 16)]).decode("cp1252", "replace"))
        elif sign in ("~", "{", "}", "\\"):
            out.append("\u00a0" if sign == "~" else sign)
        elif char:
            out.append(char)
    return "".join(out).split("\n")

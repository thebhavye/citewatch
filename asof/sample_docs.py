"""The sample Word files of the Review page: memos of an invented firm, with real law, styles, a table and footnotes.

    python sample_docs.py      (needs python-docx; the app itself does not)   -> static/samples/*.docx

The main one, for Ms Petit, holds what a reviewer meets in practice: two figures copied from last year's memo, one that
was right and has changed since, one the article never stated, and six that are right.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor
from lxml import etree

from demo_library import DOCS

FIRM = "Vauquelin & Partners"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"
NOTE = re.compile(r"\{(.+?)\}")  # a footnote, written in the text where its mark goes

PETIT = ("Your 2024 income tax: what you can deduct", "Ms Petit", "2025-03-05", [
    "You asked what you can deduct from your 2024 income. These are the rules we will apply to your return.",
    "For your 2024 income, the flat-rate deduction of 10% for professional expenses is capped at €14,171.{Article 83 of the French Tax Code.}",
    "For your 2024 income, the benefit of the family quotient is capped at €1,678 per half-share.{Article 197 of the French Tax Code.}",
    "In 2024, a deliberate error in a return carries a penalty of 45% of the tax due (article 1729 of the French Tax Code).",
    "Two more rules may help you this year:",
], [("Home help", "A tax credit of 50% of the amounts paid in 2024, up to €12,000, plus €1,500 per dependent child (article 199 sexdecies of the French Tax Code)"),
    ("Donations", "For your 2024 income, a tax reduction of 75% for gifts to organisations helping people in hardship, up to €1,000 (article 200 of the French Tax Code)")])

FRENCH = ("Vos revenus de 2024 : frais professionnels", "M. Lefèvre", "2025-03-11", [
    "Vous nous demandez comment seront déduits vos frais professionnels pour l'imposition des revenus de 2024.",
    "Pour l'imposition des revenus de 2024, la déduction forfaitaire de 10\u00a0% pour frais professionnels est limitée à 14\u00a0171\u00a0€.{Article 83 du CGI.}",
])


def w(tag: str) -> str:
    return f"{{{W}}}{tag}"


def memo(title: str, client: str, date: str, paras: list[str], table: list[tuple[str, str]] | None = None) -> bytes:
    d, notes = Document(), []
    s = d.sections[0]
    s.left_margin = s.right_margin = Cm(2.6)
    base = d.styles["Normal"]
    base.font.name, base.font.size = "Georgia", Pt(11)
    base.paragraph_format.space_after = Pt(9)
    h = d.add_paragraph()
    r = h.add_run(FIRM)
    r.bold, r.font.size, r.font.color.rgb = True, Pt(12), RGBColor(0x1F, 0x3A, 0x5F)
    h.add_run("\nTax lawyers, 14 rue de Provence, 75009 Paris").font.size = Pt(9)
    when = datetime.strptime(date, "%Y-%m-%d")
    p = d.add_paragraph(f"{client}\nParis, {when.day} {when:%B %Y}")
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    t = d.add_paragraph()
    t.paragraph_format.space_before = Pt(10)
    run = t.add_run(title)
    run.bold, run.font.size = True, Pt(15)

    def write(p, text: str) -> None:
        for i, piece in enumerate(NOTE.split(text)):
            if i % 2:
                notes.append(piece)
                mark = p.add_run()
                mark.font.superscript = True
                etree.SubElement(mark._r, w("footnoteReference")).set(w("id"), str(len(notes) + 1))
                continue
            for k, part in enumerate(re.split(r"(€[\d,]+\d|\d[\d.]*%|\d[\d\u00a0]*\u00a0[€%])", piece)):
                if part:
                    p.add_run(part).bold = bool(k % 2)  # figures in bold, so each sits in a run of its own

    for para in paras:
        write(d.add_paragraph(), para)
    if table:
        g = d.add_table(rows=0, cols=2)
        g.style = "Light Grid Accent 1"
        for a, b in table:
            cells = g.add_row().cells
            cells[0].text = a
            write(cells[1].paragraphs[0], b)
            cells[0].width, cells[1].width = Cm(3.4), Cm(12.4)
        d.add_paragraph()
    d.add_paragraph("We remain at your disposal for any question.")
    d.core_properties.created = d.core_properties.modified = when
    d.core_properties.author = FIRM
    out = io.BytesIO()
    d.save(out)
    return with_notes(out.getvalue(), notes) if notes else out.getvalue()


def with_notes(data: bytes, notes: list[str]) -> bytes:
    """Add word/footnotes.xml, which python-docx cannot write."""
    z = zipfile.ZipFile(io.BytesIO(data))
    parts = {n: z.read(n) for n in z.namelist()}
    root = etree.Element(w("footnotes"), nsmap={"w": W})
    for i, (kind, tag) in enumerate((("separator", "separator"), ("continuationSeparator", "continuationSeparator"))):
        f = etree.SubElement(root, w("footnote"))
        f.set(w("type"), kind)
        f.set(w("id"), str(i))
        etree.SubElement(etree.SubElement(etree.SubElement(f, w("p")), w("r")), w(tag))
    for i, text in enumerate(notes):
        f = etree.SubElement(root, w("footnote"))
        f.set(w("id"), str(i + 2))
        p = etree.SubElement(f, w("p"))
        r = etree.SubElement(p, w("r"))
        etree.SubElement(etree.SubElement(r, w("rPr")), w("vertAlign")).set(w("val"), "superscript")
        etree.SubElement(r, w("footnoteRef"))
        r = etree.SubElement(p, w("r"))
        etree.SubElement(etree.SubElement(r, w("rPr")), w("sz")).set(w("val"), "18")
        t = etree.SubElement(r, w("t"))
        t.text = " " + text
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    parts["word/footnotes.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    types = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>", f'<Override PartName="/word/footnotes.xml" ContentType="{types}"/></Types>'.encode())
    rels = "word/_rels/document.xml.rels"
    parts[rels] = parts[rels].replace(b"</Relationships>", f'<Relationship Id="rIdNotes" Type="{REL}" Target="footnotes.xml"/></Relationships>'.encode())
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in parts.items():
            z.writestr(n, b)
    return out.getvalue()


def main() -> None:
    out = Path(__file__).parent / "static" / "samples"
    out.mkdir(parents=True, exist_ok=True)
    files = {"Memo - Ms Petit, 2024 income tax": memo(*PETIT)}
    for doc in DOCS:
        lines = [x for x in doc["text"].split("\n") if x.strip()]
        files[doc["title"].replace(": ", " - ")] = memo(lines[0], doc["client"].strip("()").capitalize() if doc["client"].startswith("(") else doc["client"],
                                                        doc["date"], lines[1:])
    files["Note en français - frais professionnels"] = memo(*FRENCH)
    for name, data in files.items():
        (out / f"{name}.docx").write_bytes(data)
    print(f"{len(files)} Word files in {out}")


if __name__ == "__main__":
    main()

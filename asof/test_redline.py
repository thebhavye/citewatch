"""Checks on the Word output that need no graph:  python test_redline.py"""
import io
import zipfile

from lxml import etree

from checker import Checker, Finding, figures_in
from formats import as_word
from redline import NotWord, W, Word, _runs, _text, from_text, key, q, redline
from translate import faithful
from wording import doc_figures, in_english, restyle

TEXT = "Note — revenus de 2017\n\nLa déduction est limitée à 12\u00a0183\u202f€ par salarié (article 83 du CGI)."


def finding(text, **x):
    f = Finding("83", "article 83 du CGI", "2018-06-30", "document date", "figure_mismatch", {"version_id": "LEGIARTI1"},
                pos=text.index("article 83"))
    f.figures = [{"status": "outdated", "quoted_was": "12 183 € from 2017-01-01 to 2018-01-01", "in_force": "12 305 €", **x}]
    return f


def split_runs(data):
    """The same file with every run cut into single characters, as Word leaves them after edits."""
    w = Word(data)
    for p, t in {id(p): (p, "".join(_text(r) for r in _runs(p))) for _, p, *_ in w.spans}.values():
        for k in range(1, len(t)):
            w._split(p, k, k)
    return w.save()


def visible(root, accept):
    """The text after accepting or rejecting every change."""
    skip, out = q("del") if accept else q("ins"), []
    for t in root.iter(q("t"), q("delText")):
        if not any(a.tag == skip for a in t.iterancestors()):
            out.append(t.text)
    return "".join(out)


def with_footnote(body: str, note: str) -> bytes:
    """A file whose first paragraph ends with a footnote mark: the figure in the sentence, the citation in the note."""
    z = zipfile.ZipFile(io.BytesIO(from_text(body)))
    parts = {n: z.read(n) for n in z.namelist()}
    root = etree.fromstring(parts["word/document.xml"])
    run = etree.SubElement(root.find(f".//{q('p')}"), q("r"))
    etree.SubElement(run, q("footnoteReference")).set(q("id"), "2")
    parts["word/document.xml"] = etree.tostring(root)
    parts["word/footnotes.xml"] = (f'<w:footnotes xmlns:w="{W}"><w:footnote w:type="separator" w:id="0"><w:p/></w:footnote>'
                                   f'<w:footnote w:id="2"><w:p><w:r><w:footnoteRef/></w:r><w:r><w:t xml:space="preserve">{note}</w:t></w:r></w:p>'
                                   "</w:footnote></w:footnotes>").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n, b in parts.items():
            z.writestr(n, b)
    return out.getvalue()


def footnotes():
    w = Word(with_footnote("The deduction is capped at €12,183 for 2017 income.", "Article 83 of the French Tax Code; €12,183 is the cap."))
    assert w.text == "The deduction is capped at €12,183 for 2017 income. [Article 83 of the French Tax Code; €12,183 is the cap.]", w.text
    f = finding(w.text.replace("Article 83", "article 83"), quoted="€12,183", replacement="€12,305")
    assert redline(w, [f])["corrected"] == 2
    z = zipfile.ZipFile(io.BytesIO(w.save()))
    body, notes = (etree.fromstring(z.read(f"word/{n}.xml")) for n in ("document", "footnotes"))
    assert "€12,305" in visible(body, accept=True) and "€12,183" in visible(body, accept=False)
    assert "€12,305" in visible(notes, accept=True) and "€12,183" in visible(notes, accept=False)
    assert not list(notes.iter(q("commentRangeStart"))) and len(list(body.iter(q("commentRangeStart")))) == 2
    assert len(list(body.iter(q("footnoteReference")))) == 1
    w = Word(with_footnote("The deduction is capped at €12,183.", "Article 83 of the French Tax Code."))
    f = finding(w.text.replace("Article 83", "article 83"), quoted="€12,183", replacement="€12,305")
    assert redline(w, [f], skip={key(f, f.figures[0])}) == {"corrected": 0, "questioned": 0, "changed": 0}
    assert not list(w.doc.iter(q("ins"))) and not len(w.comment_root)
    assert faithful("ne peut excéder 1 791 € ou 10 %", "may not exceed €1,791 or 10%")
    assert not faithful("ne peut excéder 1 791 €", "may not exceed €1,719")


def reported():
    """What a text reports is not what it claims: a bill, an old value beside the new one, a sum in billions."""
    from refs import RefFinder
    from wording import proposed
    find = RefFinder({"15", "10", "12", "39 decies", "39 decies A", "197", "219"}).find
    nums = lambda t: [r.num for r in find(t)]  # noqa: E731
    assert nums("Articles 10 to 12 of the Bill, Article 15 of the Bill, article 15 du projet de loi") == []
    assert nums("new Article 39 decies J of the FTC") == ["39 decies J"] and nums("Article 39 decies A of the FTC") == ["39 decies A"]
    assert nums("(Article 197 of the FTC) and article 219 du CGI") == ["197", "219"]
    assert doc_figures("a turnover of at least €1.5 billion, €800 million, 3 milliards d'euros") == []
    said = "The cap is €1,807. It would be raised to €1,845. The rate is 5%."
    assert [proposed(said, said.index(x)) for x in ("€1,807", "€1,845", "5%")] == [False, True, False]
    doc = "L'article 37 porte de 38.120 € à 42.500 € la limite (article 219 du CGI)."
    f = Finding("219", "", "2023-01-16", "", "figure_mismatch", pos=doc.index("article 219"))
    f.figures = [{"quoted": "38.120 €", "status": "outdated", "in_force": "42 500 €"}, {"quoted": "42.500 €", "status": "ok", "in_force": "42 500 €"}]
    [f] = Checker._attribute(doc, [f])
    assert f.status == "ok" and not any(x.get("replacement") for x in f.figures), f.figures


def formats():
    """Every format reads to the same paragraph, and an unreadable one says why."""
    said = "The cap is €1,678 for 2024 income (article 197 of the French Tax Code)."
    odt = io.BytesIO()
    with zipfile.ZipFile(odt, "w") as z:
        t = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
        z.writestr("content.xml", f'<d xmlns:t="{t}"><t:p>The cap is €1,678<t:s/>for 2024 income (article 197 of the <t:span>French</t:span> Tax Code).</t:p></d>')
        z.writestr("meta.xml", "<m><meta:creation-date>2025-03-05T10:00:00</meta:creation-date></m>")
    rtf = rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 The cap is \'801,678 for {\b 2024} income (article 197 of the French Tax Code).\par}"
    page = f"<!DOCTYPE html><html><head><title>x</title></head><body><p>{said}</p><script>1</script></body></html>"
    for data in (from_text(said), odt.getvalue(), rtf, page.encode(), said.encode(), said.encode("cp1252"), said.encode("utf-16")):
        assert Word(*as_word(data)).text == said, (data[:20], Word(*as_word(data)).text)
    assert Word(*as_word(odt.getvalue())).created() == "2025-03-05"
    assert Word(*as_word(b"one line\nof a wrapped paragraph\n\nanother")).text == "one line of a wrapped paragraph\n\nanother"
    letter = b"Vauquelin & Partners\n\nMs Petit\nParis, 5 March 2025\n\nThe cap changed on 1 January 2026, as every year since the reform of the tax code in 2014."
    assert Word(*as_word(letter)).created() == "2025-03-05"
    for bad in (b"\xd0\xcf\x11\xe0 old", b"%PDF-1.7 broken", b"\x89PNG\x00\x00", b"   "):
        try:
            as_word(bad)
        except NotWord:
            continue
        raise AssertionError(bad)


def main():
    footnotes()
    formats()
    reported()
    assert [f[:2] for f in figures_in("12\u00a0183\u202f€ et 1 508 euros, 26,5 %")] == [(12183.0, "eur"), (1508.0, "eur"), (26.5, "pct")]
    assert restyle("12\u00a0183\u202f€", "12 305 €") == "12\u00a0305\u202f€"
    assert restyle("12183 euros", "12 305 €") == "12305 euros"
    assert restyle("531 €", "2 000 €") == "2 000 €"
    got = doc_figures("€1,678, EUR 12,305, 1,678 euros, 1.678 €, 26.5%, 26,5 %, 10 per cent, 3 years, €0.50, €2,000.")
    assert [x[0] for x in got] == [1678, 12305, 1678, 1678, 26.5, 26.5, 10, 3, 0.5, 2000], got
    assert [restyle(a, b, True) for a, b in (("€1,678", "1 791 €"), ("26.5%", "25 %"), ("10%", "8,5 %"), ("EUR 531", "2 000 €"), ("1,678 euros", "1 791 €"))] \
        == ["€1,791", "25%", "8.5%", "EUR 2,000", "1,791 euros"]
    assert [in_english(v) for v in ("1 791 €", "26,5 %", "15 018 €")] == ["€1,791", "26.5%", "€15,018"]
    for data in (from_text(TEXT), split_runs(from_text(TEXT))):
        w = Word(data)
        quoted = "12\u00a0183\u202f€"
        done = redline(w, [finding(w.text, quoted=quoted, replacement=restyle(quoted, "12 305 €"))])
        assert done == {"corrected": 1, "questioned": 0, "changed": 0}, done
        out = w.save()
        root = etree.fromstring(zipfile.ZipFile(io.BytesIO(out)).read("word/document.xml"))
        before = TEXT.replace("\n\n", "")
        assert visible(root, accept=False) == before
        assert visible(root, accept=True) == before.replace("183", "305")
        again = Word(out)
        assert "12\u00a0305" in again.text and "12\u00a0183" not in again.text and len(again.comment_root) == 1
    w = Word(from_text(TEXT))
    done = redline(w, [finding(w.text, quoted="12\u00a0183\u202f€", status="ok", later={"to": "14 555 €", "on": "2026-01-01"})])
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(w.save())).read("word/document.xml"))
    assert done["changed"] == 1 and visible(root, accept=True) == visible(root, accept=False) == TEXT.replace("\n\n", "")
    assert "14\u00a0555\u202f€ today" in "".join(w.comment_root.itertext())
    w = Word(from_text(TEXT))
    f = finding(w.text, quoted="12\u00a0183\u202f€", status="ok", later={"to": "14 555 €", "on": "2026-01-01"})
    assert redline(w, [f], update={key(f, f.figures[0])}) == {"corrected": 1, "questioned": 0, "changed": 0}
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(w.save())).read("word/document.xml"))
    assert "14\u00a0555\u202f€" in visible(root, accept=True) and "12\u00a0183" in visible(root, accept=False)
    two = "Majoration de 40 % (article 1729 du CGI) et plafond de 9 € (article 83 du CGI)."
    a = Finding("1729", "", "2020-01-01", "", "ok", pos=two.index("article 1729"))
    b = Finding("83", "", "2020-01-01", "", "figure_mismatch", pos=two.index("article 83"))
    a.figures = [{"quoted": "40 %", "status": "ok"}, {"quoted": "9 €", "status": "not_in_force_text"}]
    b.figures = [{"quoted": "40 %", "status": "not_in_force_text"}, {"quoted": "9 €", "status": "not_in_force_text"}]
    Checker._attribute(two, [a, b])
    assert [[x["quoted"] for x in f.figures] for f in (a, b)] == [["40 %"], ["9 €"]]
    print("word output: ok")


if __name__ == "__main__":
    main()

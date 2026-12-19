"""PDF: PyMuPDF reflow, MinerU import, epub/md/txt export, finalize on the result."""
import json
import zipfile

import pytest

pymupdf = pytest.importorskip("pymupdf")

from ainiee_translate import cache_io, export, parse, pdf_read, plain_export  # noqa: E402

BODY = 11
LINE = 15


def _book(path, toc=True):
    """Three pages: running head + page number on each, a chapter heading, indented paragraphs,
    an italic word, a hyphenated break that is a real compound and one that is not, a paragraph
    that continues on the next page, a scene break, a second chapter."""
    doc = pymupdf.open()
    pages = [
        [("Chapter One", 20, "tibo", 72),
         ("The keeper of the lantern had a plan for the transportation", BODY, "tiro", 90),
         ("of the wheat-", BODY, "tiro", 72),
         ("colored grain, and the ", BODY, "tiro", 72, ("Gull", "tiit"), (" was ready.", "tiro")),
         ("Nobody asked about the transpor-", BODY, "tiro", 90),
         ("tation of the lamps, which went on across the long night and", BODY, "tiro", 72)],
        [("into the morning without a word from anyone at all.", BODY, "tiro", 72),
         ("* * *", BODY, "tiro", 250),
         ("Later the harbor slept.", BODY, "tiro", 90)],
        [("Chapter Two", 20, "tibo", 72),
         ("Morning came to the quay.", BODY, "tiro", 90)],
    ]
    for n, lines in enumerate(pages, 1):
        page = doc.new_page(width=420, height=600)
        page.insert_text((150, 30), "THE LANTERN KEEPER", fontsize=8, fontname="tiro")
        page.insert_text((205, 580), str(n), fontsize=8, fontname="tiro")
        y = 80
        for ln in lines:
            text, size, font, x = ln[:4]
            if text == "* * *":
                y += LINE
            page.insert_text((x, y), text, fontsize=size, fontname=font)
            x += pymupdf.get_text_length(text, fontname=font, fontsize=size)
            for t, f in ln[4:]:
                page.insert_text((x, y), t, fontsize=size, fontname=f)
                x += pymupdf.get_text_length(t, fontname=f, fontsize=size)
            y += LINE * (2 if size > BODY else 1) + (LINE if text == "* * *" else 0)
    if toc:
        doc.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 3]])
    doc.save(path)
    return path


def _texts(cf, kind=None):
    return [it.source_text for it in cf.items if kind is None or it.extra["tag_type"] == kind]


def test_pymupdf_reflows_paragraphs(tmp_path):
    cf = pdf_read.read_pdf(_book(tmp_path / "b.pdf"))
    paras = _texts(cf, "p")
    assert paras[0] == ("The keeper of the lantern had a plan for the transportation of the wheat-colored "
                        "grain, and the <i>Gull</i> was ready.")
    # the soft break is joined (the word exists elsewhere); the paragraph crosses the page
    assert paras[1] == ("Nobody asked about the transportation of the lamps, which went on across the long "
                        "night and into the morning without a word from anyone at all.")
    assert paras[2] == "Later the harbor slept."
    assert not any("LANTERN KEEPER" in t or t.strip().isdigit() for t in _texts(cf))   # furniture dropped
    later = next(it for it in cf.items if it.source_text == "Later the harbor slept.")
    assert later.extra["pdf"]["scene"] is True


def test_outline_becomes_toc_items_and_sections(tmp_path):
    cf = pdf_read.read_pdf(_book(tmp_path / "b.pdf"))
    toc = [it for it in cf.items if it.extra["tag_type"] == "ncx_text"]
    assert [t.source_text for t in toc] == ["Chapter One", "Chapter Two"]
    sec = {it.source_text: it.extra["item_id"] for it in cf.items if it.extra["tag_type"] != "ncx_text"}
    assert sec["Chapter One"] == sec["Later the harbor slept."] == "s001"
    assert sec["Chapter Two"] == sec["Morning came to the quay."] == "s002"


def test_without_outline_sections_split_at_top_headings(tmp_path):
    cf = pdf_read.read_pdf(_book(tmp_path / "b.pdf", toc=False))
    assert not [it for it in cf.items if it.extra["tag_type"] == "ncx_text"]
    assert {it.extra["item_id"] for it in cf.items} == {"s001", "s002"}


def test_scanned_pdf_is_refused(tmp_path, capsys):
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "scan.pdf")
    assert parse.main(["--input", str(tmp_path / "scan.pdf"), "--out", str(tmp_path / "c.json")]) == 1
    assert "mineru" in capsys.readouterr().err


def test_mineru_content_list_import(tmp_path):
    out = tmp_path / "mineru" / "b" / "auto"
    (out / "images").mkdir(parents=True)
    (out / "images" / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (out / "b_content_list.json").write_text(json.dumps([
        {"type": "header", "text": "RUNNING HEAD", "page_idx": 0},
        {"type": "text", "text": "Chapter One", "text_level": 1, "page_idx": 0},
        {"type": "text", "text": "First paragraph.", "page_idx": 0},
        {"type": "image", "img_path": "images/fig.png", "image_caption": ["Figure 1. A lamp."], "page_idx": 0},
        {"type": "equation", "text": "$$E = mc^2$$", "text_format": "latex", "page_idx": 1},
        {"type": "text", "text": "After the formula.", "page_idx": 1},
        {"type": "page_number", "text": "2", "page_idx": 1},
        {"type": "text", "text": "Chapter Two", "text_level": 1, "page_idx": 1},
        {"type": "text", "text": "Second.", "page_idx": 1},
    ]), encoding="utf-8")
    blocks, _ = pdf_read.read_mineru(str(tmp_path / "mineru"), "b")
    assert [(b["kind"], b["text"]) for b in blocks] == [
        ("h", "Chapter One"), ("p", "First paragraph."), ("caption", "Figure 1. A lamp."),
        ("p", "After the formula."), ("h", "Chapter Two"), ("p", "Second.")]
    assert blocks[2]["blocks"][0]["type"] == "image" and blocks[2]["blocks"][0]["src"].endswith("fig.png")
    assert blocks[3]["blocks"] == [{"type": "equation", "latex": "$$E = mc^2$$"}]
    toc, items = pdf_read._sections(blocks, [])
    assert [it.extra["item_id"] for it in items] == ["s001"] * 4 + ["s002"] * 2


def test_export_epub_md_txt_and_finalize(tmp_path, capsys):
    pdf = _book(tmp_path / "b.pdf")
    cache = tmp_path / "work" / "cache.json"
    cache.parent.mkdir()
    assert parse.main(["--input", str(pdf), "--out", str(cache)]) == 0
    proj = cache_io.load_cache(str(cache))
    for it in cache_io.iter_items(proj):
        it.translated_text = "译" + it.source_text
        it.translation_status = 1
    cache_io.save_cache(proj, str(cache))
    capsys.readouterr()
    out = tmp_path / "out"
    assert export.main(["--cache", str(cache), "--output", str(out), "--input", str(pdf),
                        "--finalize", "--name", "灯"]) == 0
    rep = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rep["paragraphs_verified"] == len([it for it in cache_io.iter_items(proj)
                                              if it.extra["tag_type"] != "ncx_text"])
    with zipfile.ZipFile(out / "灯.epub") as z:
        nav = z.read("OEBPS/nav.xhtml").decode()
        assert "译Chapter One" in nav and "s002.xhtml" in nav
        s1 = z.read("OEBPS/s001.xhtml").decode()
        assert '<hr class="scene"/>' in s1 and "<i>Gull</i>" in s1
    md = (out / "灯.md").read_text(encoding="utf-8")
    assert "# 译Chapter One" in md and "*Gull*" in md and "* * *" in md
    txt = (out / "灯.txt").read_text(encoding="utf-8")
    assert "Gull" in txt and "*Gull*" not in txt and "#" not in txt
    assert rep["plain"] == [str(out / "灯.md"), str(out / "灯.txt")]


def test_plain_export_off(tmp_path, capsys):
    pdf = _book(tmp_path / "b.pdf")
    cache = tmp_path / "c.json"
    parse.main(["--input", str(pdf), "--out", str(cache)])
    out = tmp_path / "out"
    assert export.main(["--cache", str(cache), "--output", str(out), "--input", str(pdf), "--plain", "none"]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["b_translated.epub"]


def test_plain_export_reads_spine_order(tmp_path):
    """md/txt follow the spine (not the zip order) and skip the nav document."""
    p = tmp_path / "x.epub"
    page = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>{}</body></html>')
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="o/p.opf"/></rootfiles></container>')
        z.writestr("o/b.xhtml", page.format("<h2>Two</h2><blockquote><p>quoted <em>here</em></p></blockquote>"))
        z.writestr("o/a.xhtml", page.format("<h1>One</h1><p>Hello <b>bold</b>.<br/>Next line</p><ul><li>item</li></ul>"))
        z.writestr("o/nav.xhtml", page.format("<nav><ol><li>One</li></ol></nav>"))
        z.writestr("o/p.opf", '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
                   '<item id="a" href="a.xhtml"/><item id="b" href="b.xhtml"/><item id="n" href="nav.xhtml" properties="nav"/>'
                   '</manifest><spine><itemref idref="n"/><itemref idref="a"/><itemref idref="b"/></spine></package>')
    assert plain_export.render(str(p), md=True) == (
        "# One\n\nHello **bold**.\nNext line\n\n- item\n\n## Two\n\n> quoted *here*\n")
    assert plain_export.render(str(p), md=False).startswith("One\n\nHello bold.\nNext line\n\nitem\n\nTwo")

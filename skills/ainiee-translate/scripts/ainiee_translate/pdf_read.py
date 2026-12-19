"""PDF -> CacheFile, two backends:

  pymupdf (default)  text-layer PDFs (e-books, calibre exports): rebuilds paragraphs from the page
                     layout — drops running heads / page numbers / watermark lines, finds headings by
                     font size, joins lines and pages, keeps italics as <i>…</i>, scene breaks.
  mineru             scanned or complex PDFs (formulas, tables): imports a MinerU result
                     (`*_content_list.json`). Run MinerU yourself (GPU box) and pass --mineru-dir,
                     or let parse run it with $AINIEE_MINERU_CMD (default `mineru`).

Items look like the epub reader's, so scope / chapters / finalize work unchanged:
  extra.item_id   section id ("toc" for the outline entries, "s001"… for the sections)
  extra.tag_type  "ncx_text" (outline entry) | "h1".."h3" | "p"
  extra.pdf       {"page": n, "kind": "toc|h|p|caption|note", "scene": True (break before),
                   "blocks": [{"type": "image|table|equation", …}] (non-text content before it)}
"""
import collections
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from ._vendor.ModuleFolders.Service.Cache.CacheFile import CacheFile
from ._vendor.ModuleFolders.Service.Cache.CacheItem import CacheItem

_STYLE_WORDS = re.compile(r"italic|oblique|bold|black|heavy|semibold|demi", re.I)
_URL = re.compile(r"(?:www\.|https?://|\.(?:com|net|org)\b)", re.I)
_END_PUNCT = re.compile(r"[.!?:;…\"”’)\]]$")
_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "\u00ad": ""}
_WORD = re.compile(r"[A-Za-z]+")
_SCENE = re.compile(r"[*·•#~◆◇❖✦⁂\s]+")


class ScannedPDF(Exception):
    pass


def _clean(s: str) -> str:
    for a, b in _LIGATURES.items():
        s = s.replace(a, b)
    return s


# ------------------------------------------------------------------ pymupdf ----
def _lines(doc):
    """-> pages: [[line, …], …]; line = dict(x0,y0,x1,y1,size,spans=[(text, font, flags)], block)."""
    pages = []
    for page in doc:
        out = []
        for b in page.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for ln in b["lines"]:
                spans = [(_clean(s["text"]), s["font"], s["flags"], s["size"]) for s in ln["spans"] if s["text"]]
                if not "".join(s[0] for s in spans).strip():
                    continue
                sizes = collections.Counter()
                for t, _, _, sz in spans:
                    sizes[round(sz * 2) / 2] += len(t.strip())
                x0, y0, x1, y1 = ln["bbox"]
                ln = dict(x0=x0, y0=y0, x1=x1, y1=y1, size=sizes.most_common(1)[0][0],
                          spans=[(t, f, fl) for t, f, fl, _ in spans], block=b["number"])
                last = out[-1] if out else None
                # a justified line can come back as one "line" per word run on the same baseline
                if last and last["block"] == ln["block"] and abs(last["y0"] - y0) < 1.5 and x0 >= last["x1"] - 1:
                    if not last["spans"][-1][0].endswith(" "):
                        last["spans"].append((" ", last["spans"][-1][1], last["spans"][-1][2]))
                    last["spans"].extend(ln["spans"])
                    last["x1"] = max(last["x1"], x1)
                    continue
                out.append(ln)
        pages.append(out)
    return pages


def _key(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text.strip().lower()))


def _furniture(pages, height: float) -> set:
    """Line keys that are page furniture: page numbers and running heads/footers in the top or
    bottom band, and watermark/URL lines, repeated on enough pages."""
    on_pages = collections.defaultdict(set)
    banded = collections.defaultdict(int)
    for pn, lines in enumerate(pages):
        for ln in lines:
            k = _key("".join(s[0] for s in ln["spans"]))
            on_pages[k].add(pn)
            if ln["y0"] < height * 0.1 or ln["y1"] > height * 0.9:
                banded[k] += 1
    need = max(3, len(pages) * 0.03)
    out = set()
    for k, ps in on_pages.items():
        if re.fullmatch(r"[#ivxlc\s.\-–—]*", k) and banded[k] >= len(ps) / 2:      # page numbers
            out.add(k)
        elif len(ps) >= need and len(k) <= 80 and (banded[k] >= len(ps) * 0.8 or _URL.search(k)):
            out.add(k)
    return out


def _font_style(pages, body: float):
    """-> f(page_no, font, flags) -> 'i' | 'b' | ''. Uses flags / font names; a font that hides
    them (Type3, as in calibre exports) is italic when it is not its page's main body font."""
    per_page, whole = [], collections.Counter()
    for lines in pages:
        c = collections.Counter()
        for ln in lines:
            if abs(ln["size"] - body) < 0.6:
                for t, f, _ in ln["spans"]:
                    c[f] += len(t)
        per_page.append(c)
        whole.update(c)
    # a font subset is shared by neighbouring pages: rank by the whole book, so a page that is
    # mostly italic (an epigraph) still finds its regular font
    main = {pn: max(c, key=lambda f: (whole[f], c[f])) if c else None for pn, c in enumerate(per_page)}
    def style(pn, font, flags):
        n = font.lower()
        if flags & 0b10 or "italic" in n or "oblique" in n:
            return "i"
        if flags & 0b10000 or _STYLE_WORDS.search(n):
            return "b"
        if n.startswith("type3") or not n:
            return "" if main.get(pn) in (None, font) else "i"
        return ""
    return style


def _marked(spans, style, pn) -> str:
    out = []
    for t, f, fl in spans:
        m = style(pn, f, fl) if t.strip() else ""
        out.append(f"<{m}>{t}</{m}>" if m else t)
    return "".join(out)


def _tidy(text: str) -> str:
    text = re.sub(r"</([ib])>(\s*)<\1>", r"\2", text)                 # one italic run across spans/lines
    text = re.sub(r"<([ib])>(\s+)", r"\2<\1>", text)
    text = re.sub(r"(\s+)</([ib])>", r"</\2>\1", text)
    text = re.sub(r"<([ib])></\1>", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def _join(a: str, b: str, vocab: set) -> str:
    """Join two lines of one paragraph: a line-end hyphen is dropped only when the joined word is
    used elsewhere in the book ("transpor-" + "tation"), kept for compounds ("wheat-" + "colored")."""
    plain_a = re.sub(r"</?[ib]>", "", a).rstrip()
    if plain_a.endswith("-") and not plain_a.endswith("--"):
        m1 = _WORD.search(plain_a[::-1][1:]) if len(plain_a) > 1 else None
        m2 = _WORD.match(re.sub(r"^(?:</?[ib]>)+", "", b.lstrip()))
        if m1 and m2 and m2.group()[0].islower() and (m1.group()[::-1] + m2.group()).lower() in vocab:
            return re.sub(r"-((?:</?[ib]>)*)\s*$", r"\1", a) + b.lstrip()      # the hyphen may sit inside </i>
        return a.rstrip() + b.lstrip()
    if plain_a.endswith(("—", "–", "/")) or b.lstrip().startswith(("—", "–")):
        return a.rstrip() + b.lstrip()
    return a.rstrip() + " " + b.lstrip()


def read_pymupdf(path: str) -> tuple[list[dict], list[list]]:
    """-> (blocks, outline). block = dict(kind, text, page, level?, scene?)."""
    import pymupdf
    doc = pymupdf.open(path)
    pages = _lines(doc)
    total = sum(len("".join(s[0] for s in ln["spans"])) for ls in pages for ln in ls)
    if doc.page_count and total / doc.page_count < 100:
        raise ScannedPDF(f"{path}: {total} text characters over {doc.page_count} pages — a scanned PDF "
                         "has no text layer; use --pdf-backend mineru")
    height = doc[0].rect.height if doc.page_count else 792
    width = doc[0].rect.width if doc.page_count else 612
    sizes = collections.Counter()
    for ls in pages:
        for ln in ls:
            sizes[ln["size"]] += sum(len(s[0]) for s in ln["spans"])
    body = sizes.most_common(1)[0][0]
    furniture = _furniture(pages, height)
    style = _font_style(pages, body)
    head_sizes = sorted({s for s in sizes if s >= body * 1.15}, reverse=True)
    level = {s: min(i + 1, 3) for i, s in enumerate(head_sizes)}
    body_lines = [ln for ls in pages for ln in ls if abs(ln["size"] - body) < 0.6]
    margin = collections.Counter(round(ln["x0"]) for ln in body_lines).most_common(1)[0][0]
    right = collections.Counter(round(ln["x1"]) for ln in body_lines).most_common(1)[0][0]
    steps = collections.Counter()
    for ls in pages:
        bl = [ln for ln in ls if abs(ln["size"] - body) < 0.6]
        for p, q in zip(bl, bl[1:]):
            if q["y0"] > p["y0"]:
                steps[round(q["y0"] - p["y0"])] += 1
    spacing = steps.most_common(1)[0][0] if steps else body * 1.2
    vocab = {w.lower() for ls in pages for ln in ls for w in _WORD.findall("".join(s[0] for s in ln["spans"]))}

    blocks, para, prev, scene = [], None, None, False
    removed = collections.Counter()

    def close():
        nonlocal para
        if para:
            para["text"] = _tidy(para["text"])
            if re.sub(r"</?[ib]>", "", para["text"]).strip():
                blocks.append(para)
        para = None

    for pn, lines in enumerate(pages):
        for ln in lines:
            raw = "".join(s[0] for s in ln["spans"])
            if _key(raw) in furniture:
                removed[raw.strip()] += 1
                continue
            if _SCENE.fullmatch(raw.strip()):                          # "* * *" scene separator
                close()
                prev, scene = None, True
                continue
            text = _marked(ln["spans"], style, pn)
            if ln["size"] in level:
                close()
                h = _tidy(text)
                m = re.fullmatch(r"<([ib])>([^<]*)</\1>", h)              # a heading set wholly in bold
                blocks.append(dict(kind="h", level=level[ln["size"]], text=m.group(2) if m else h,
                                   page=pn + 1, scene=False))
                prev, scene = None, False
                continue
            indent = ln["x0"] - margin > body * 0.3
            same_page = prev is not None and prev["page"] == pn
            gap = ln["y0"] - prev["ln"]["y0"] if same_page else 0
            if same_page and gap > spacing * 1.8:
                scene = True
            prev_short = prev is not None and prev["ln"]["x1"] < right - body * 2 \
                and _END_PUNCT.search(re.sub(r"</?[ib]>", "", prev["text"]).rstrip())
            new = para is None or indent or scene or (same_page and gap > spacing * 1.3) or prev_short
            if new:
                close()
                para = dict(kind="p", text=text, page=pn + 1, scene=scene)
                scene = False
            else:
                para["text"] = _join(para["text"], text, vocab)
            prev = dict(page=pn, ln=ln, text=text)
    close()
    outline = [[lvl, _clean(title).strip(), page] for lvl, title, page, *_ in doc.get_toc(simple=False)]
    if removed:
        top = ", ".join(f"{t[:30]!r}×{n}" for t, n in removed.most_common(5))
        print(f"pdf: dropped {sum(removed.values())} page-furniture line(s): {top}", file=sys.stderr)
    return blocks, outline


# ------------------------------------------------------------------- mineru ----
def run_mineru(pdf: str, out_dir: str) -> str:
    cmd = shlex.split(os.environ.get("AINIEE_MINERU_CMD", "mineru")) + ["-p", pdf, "-o", out_dir]
    print("mineru: " + " ".join(shlex.quote(c) for c in cmd), file=sys.stderr)
    subprocess.run(cmd, check=True)
    return out_dir


def read_mineru(result_dir: str, pdf_stem: str | None = None) -> tuple[list[dict], list]:
    """Blocks from MinerU's `*_content_list.json` (pipeline or vlm backend)."""
    found = sorted(Path(result_dir).rglob("*_content_list.json"))
    if pdf_stem:
        found = [p for p in found if p.name == f"{pdf_stem}_content_list.json"] or found
    if not found:
        raise FileNotFoundError(f"no *_content_list.json under {result_dir} (run MinerU first)")
    src = found[0]
    rows = json.loads(src.read_text(encoding="utf-8"))
    blocks, pending = [], []

    def text_block(kind, text, page, lvl=None):
        text = _clean(text or "").strip()
        if not text:
            return
        b = dict(kind=kind, text=text, page=page, scene=False)
        if lvl:
            b["level"] = min(int(lvl), 3)
        if pending:
            b["blocks"] = list(pending)
            pending.clear()
        blocks.append(b)

    for r in rows:
        t, page = r.get("type"), int(r.get("page_idx", 0)) + 1
        if t in ("header", "footer", "page_number", "aside_text"):
            continue
        if t == "text":
            text_block("h" if r.get("text_level") else "p", r.get("text"), page, r.get("text_level"))
        elif t == "list":
            for li in r.get("list_items") or []:
                text_block("p", li, page)
        elif t == "page_footnote":
            text_block("note", r.get("text"), page)
        elif t in ("image", "table", "equation", "chart"):
            b = {"type": "image" if t == "chart" else t}
            if r.get("img_path"):
                b["src"] = str((src.parent / r["img_path"]).resolve())
            if t == "table" and r.get("table_body"):
                b["html"] = r["table_body"]
            if t == "equation":
                b["latex"] = r.get("text", "")
            pending.append(b)
            for cap in (r.get(f"{t}_caption") or r.get("image_caption") or []) + (r.get(f"{t}_footnote") or []):
                text_block("caption", cap, page)
        elif r.get("text"):
            text_block("p", r["text"], page)
    if pending:
        if blocks:
            blocks[-1].setdefault("after", []).extend(pending)
        else:
            blocks.append(dict(kind="p", text="", page=1, scene=False, blocks=pending))
    return [b for b in blocks if b["text"] or b.get("blocks")], []


# ------------------------------------------------------------- to CacheFile ----
def _sections(blocks, outline) -> tuple[list[CacheItem], list[CacheItem]]:
    """Assign each block a section id. With an outline: a section starts at its page, at the
    next heading on that page (several entries on one page take successive headings). Without
    one: at every top-level heading."""
    sec_of = [0] * len(blocks)
    toc_items = []
    if outline:
        by_page = collections.defaultdict(list)
        for n, (_, _, page) in enumerate(outline):
            by_page[page].append(n + 1)
        cur, first_on = 0, {}
        for i, b in enumerate(blocks):
            first_on.setdefault(b["page"], i)
        starts = {}
        for page, secs in by_page.items():
            idx = [i for i, b in enumerate(blocks) if b["page"] == page and b["kind"] == "h"]
            for s, i in zip(secs, idx):
                starts.setdefault(i, []).append(s)
            for s in secs[len(idx):]:                              # no heading left: the page start
                i = first_on.get(page)
                if i is None:                                      # blank page: the next block
                    i = next((j for j, b in enumerate(blocks) if b["page"] > page), None)
                if i is not None:
                    starts.setdefault(i, []).append(s)
        for i in range(len(blocks)):
            if i in starts:
                cur = max(starts[i])
            sec_of[i] = cur
        for n, (lvl, title, page) in enumerate(outline):
            if title:
                toc_items.append(CacheItem(source_text=title, extra={
                    "item_id": "toc", "tag_type": "ncx_text",
                    "pdf": {"kind": "toc", "level": int(lvl), "page": page, "target": f"s{n + 1:03d}"}}))
    else:
        top = min((b.get("level", 9) for b in blocks if b["kind"] == "h"), default=None)
        cur = 0
        for i, b in enumerate(blocks):
            if b["kind"] == "h" and b.get("level") == top:
                cur += 1
            sec_of[i] = cur
    items = []
    for b, s in zip(blocks, sec_of):
        pdf = {"page": b["page"], "kind": b["kind"]}
        for k in ("scene", "blocks", "after"):
            if b.get(k):
                pdf[k] = b[k]
        tag = f"h{b['level']}" if b["kind"] == "h" else "p"
        items.append(CacheItem(source_text=b["text"], extra={"item_id": f"s{s:03d}", "tag_type": tag, "pdf": pdf}))
    return toc_items, items


def read_pdf(path, backend: str = "pymupdf", mineru_dir: str | None = None) -> CacheFile:
    path = str(path)
    if backend == "mineru":
        if not mineru_dir:
            mineru_dir = run_mineru(path, os.path.join(os.path.dirname(os.path.abspath(path)),
                                                       Path(path).stem + "_mineru"))
        blocks, outline = read_mineru(mineru_dir, Path(path).stem)
        try:
            import pymupdf
            outline = [[l, _clean(t).strip(), p] for l, t, p, *_ in pymupdf.open(path).get_toc(simple=False)]
        except Exception:
            outline = []
    elif backend == "pymupdf":
        blocks, outline = read_pymupdf(path)
    else:
        raise ValueError(f"unknown pdf backend: {backend}")
    toc, items = _sections(blocks, outline)
    return CacheFile(items=toc + items)

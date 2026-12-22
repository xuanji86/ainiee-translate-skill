"""EPUB -> Markdown / plain text, in reading (spine) order.

Works on any exported epub (from an epub or a PDF project): headings become `#`, italics `*…*`,
bold `**…**`, scene breaks `* * *`, list items `- `, block quotes `> `. Images, tables and the
navigation document are left out; footnote markers stay as their text.

  python -m ainiee_translate.plain_export book_translated.epub [--formats md,txt] [--out-dir DIR]
"""
import argparse
import posixpath
import re
from pathlib import Path
from zipfile import ZipFile

from lxml import etree as E

from ._vendor.ModuleFolders.Domain.FileReader.EpubReader import INLINE_MARKS, class_mark

_BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "hr", "pre", "figcaption", "dt", "dd"}
# an empty paragraph that only spaces two scenes apart (<p class="spaceBreak"> </p>)
# lazy: by class name only; a book that marks scenes with an anonymous empty <p> (calibre35) needs its class added here
_SCENE = re.compile(r"(?:space|scene|section)[-_ ]?break", re.I)
_SKIP = {"script", "style", "head", "nav", "img", "svg", "table", "figure"}


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def spine_docs(epub: str) -> list[tuple[str, bytes]]:
    with ZipFile(epub) as z:
        c = E.fromstring(z.read("META-INF/container.xml"))
        opf = c.xpath('//*[local-name()="rootfile"]/@full-path')[0]
        root = E.fromstring(z.read(opf))
        base = posixpath.dirname(opf)
        items = {i.get("id"): i for i in root.xpath('//*[local-name()="manifest"]/*[local-name()="item"]')}
        out = []
        for ref in root.xpath('//*[local-name()="spine"]/*[local-name()="itemref"]'):
            it = items.get(ref.get("idref"))
            if it is None or ref.get("linear") == "no" or "nav" in (it.get("properties") or "").split():
                continue
            name = posixpath.normpath(posixpath.join(base, it.get("href").split("#")[0]))
            try:
                out.append((name, z.read(name)))
            except KeyError:
                continue
        return out


def _inline(el, md: bool) -> str:
    """Text of an inline subtree with emphasis marks."""
    parts = [el.text or ""]
    for ch in el:
        tag = _local(ch.tag)
        if tag in _SKIP:
            parts.append(ch.tail or "")
            continue
        if tag == "br":
            parts.append("\n")
        else:
            inner = _inline(ch, md)
            m = next((k for k, tags in INLINE_MARKS.items() if tag in tags), None) or \
                next((x for x in map(class_mark, (ch.get("class") or "").split()) if x), None)
            mark = {"i": "*", "b": "**"}.get(m, "") if md else ""
            if mark and inner.strip():
                lead, core, trail = re.match(r"^(\s*)(.*?)(\s*)$", inner, re.S).groups()
                inner = f"{lead}{mark}{core}{mark}{trail}"
            parts.append(inner)
        parts.append(ch.tail or "")
    return "".join(parts)


def _blocks(el, md: bool, out: list, quote: int = 0):
    """Append (kind, text) per block element, depth first; inline-only containers become one block."""
    tag = _local(el.tag)
    if tag in _SKIP:
        return
    has_block = any(_local(c.tag) in _BLOCK for c in el)
    if tag == "hr":
        out.append(("hr", ""))
    elif tag in _BLOCK and not has_block:
        text = re.sub(r"[ \t\r\f\v]*\n[ \t\r\f\v]*", "\n", re.sub(r"[ \t\r\f\v]+", " ", _inline(el, md))).strip()
        if text:
            out.append((tag, ("> " * quote) + text if md and quote else text))
        elif _SCENE.search(el.get("class") or ""):
            out.append(("hr", ""))
    else:
        if el.text and el.text.strip() and tag not in ("html", "body"):
            out.append(("p", el.text.strip()))
        for c in el:
            _blocks(c, md, out, quote + (tag == "blockquote"))
            if c.tail and c.tail.strip() and tag not in ("html",):
                out.append(("p", c.tail.strip()))


def render(epub: str, md: bool) -> str:
    lines = []
    parser = E.XMLParser(recover=True, resolve_entities=False)
    for _, data in spine_docs(epub):
        root = E.fromstring(data, parser)
        if root is None:
            continue
        body = next((e for e in root.iter() if _local(e.tag) == "body"), root)
        blocks = []
        _blocks(body, md, blocks)
        for kind, text in blocks:
            if kind == "hr":
                lines.append("* * *")
            elif md and re.fullmatch(r"h[1-6]", kind):
                lines.append("#" * int(kind[1]) + " " + text.replace("\n", " "))
            elif md and kind == "li":
                lines.append("- " + text)
            else:
                lines.append(text)
        if blocks:
            lines.append("")
    text = "\n\n".join(l for l in lines if l is not None)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def export(epub: str, formats=("md", "txt"), out_dir: str | None = None) -> list[str]:
    p = Path(epub)
    d = Path(out_dir) if out_dir else p.parent
    d.mkdir(parents=True, exist_ok=True)
    written = []
    for fmt in formats:
        dst = d / f"{p.stem}.{fmt}"
        dst.write_text(render(epub, md=(fmt == "md")), encoding="utf-8")
        written.append(str(dst))
    return written


def parse_formats(s: str) -> list[str]:
    fs = [f.strip().lower() for f in (s or "").split(",") if f.strip()]
    if fs in ([], ["none"]):
        return []
    bad = [f for f in fs if f not in ("md", "txt")]
    if bad:
        raise ValueError(f"unknown format(s): {bad} (md, txt or none)")
    return fs


def main(argv=None):
    ap = argparse.ArgumentParser(description="epub -> md / txt")
    ap.add_argument("epub")
    ap.add_argument("--formats", default="md,txt")
    ap.add_argument("--out-dir")
    a = ap.parse_args(argv)
    for w in export(a.epub, parse_formats(a.formats), a.out_dir):
        print(f"wrote {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

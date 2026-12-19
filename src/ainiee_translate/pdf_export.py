"""Write a parsed-from-PDF CacheFile as a reflowed EPUB 3 (with an NCX for older readers).

One xhtml per section (extra.item_id), the outline entries (tag_type ncx_text) become the
navigation, translated text where there is one (status 1/2) and the source elsewhere. The PDF's
page layout is not kept. A cover is taken from the source PDF when its first page is one image.
The result is a normal epub: `export --finalize` and the md/txt export work on it unchanged.
"""
import html
import mimetypes
import os
import re
import uuid
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

_MARK = re.compile(r"&lt;(/?)([ib])&gt;")
CSS = """body{line-height:1.6;margin:0 5%}
p{text-indent:2em;margin:0}
h1,h2,h3{text-align:center;margin:1.5em 0 1em}
p.caption,p.note{text-indent:0;font-size:.9em;text-align:center}
hr.scene{border:0;margin:1em 0;text-align:center}
hr.scene:after{content:"* * *"}
figure{text-align:center;margin:1em 0}
img{max-width:100%}
"""


def _text(it) -> str:
    t = it.translated_text if int(it.translation_status) in (1, 2) and (it.translated_text or "").strip() \
        else it.source_text
    return _MARK.sub(r"<\1\2>", html.escape((t or "").strip(), quote=False))


def _block(b: dict, media: dict) -> str:
    if b.get("type") == "table" and b.get("html"):
        return f'<div class="table">{b["html"]}</div>'
    if b.get("type") == "equation" and not b.get("src"):
        return f'<p class="equation">{html.escape(b.get("latex", ""))}</p>'
    src = b.get("src")
    if src and os.path.exists(src):
        name = media.setdefault(src, f"images/img{len(media) + 1:04d}{Path(src).suffix.lower() or '.png'}")
        return f'<figure><img src="{name}" alt=""/></figure>'
    return ""


def _xhtml(title: str, body: str, lang: str) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
            f'lang="{lang}" xml:lang="{lang}"><head><meta charset="utf-8"/><title>{html.escape(title)}</title>'
            f'<link rel="stylesheet" type="text/css" href="style.css"/></head><body>\n{body}\n</body></html>\n')


def _cover(pdf_path: str | None) -> tuple[bytes, str] | None:
    """The first page's image when that page is a single full-page picture and has no text."""
    if not pdf_path or not os.path.exists(pdf_path):
        return None
    try:
        import pymupdf
        doc = pymupdf.open(pdf_path)
        page = doc[0]
        imgs = page.get_images(full=True)
        if page.get_text().strip() or len(imgs) != 1:
            return None
        img = doc.extract_image(imgs[0][0])
        return img["image"], img["ext"]
    except Exception:
        return None


def write_epub(cache_file, out_path, source_pdf: str | None = None, title: str | None = None,
               author: str = "", lang: str = "zh-CN") -> str:
    sections: dict[str, list] = {}
    toc = []
    for it in cache_file.items:
        ex = it.extra or {}
        if ex.get("tag_type") == "ncx_text":
            toc.append(it)
        else:
            sections.setdefault(ex.get("item_id") or "s000", []).append(it)
    media: dict[str, str] = {}
    files = {}
    for sid, items in sections.items():
        out = []
        for it in items:
            pdf = (it.extra or {}).get("pdf") or {}
            if pdf.get("scene"):
                out.append('<hr class="scene"/>')
            out += [x for x in (_block(b, media) for b in pdf.get("blocks") or []) if x]
            text = _text(it)
            if text:
                tag = (it.extra or {}).get("tag_type") or "p"
                cls = f' class="{pdf["kind"]}"' if pdf.get("kind") in ("caption", "note") else ""
                out.append(f"<{tag}{cls}>{text}</{tag}>" if tag.startswith("h") else f"<p{cls}>{text}</p>")
            out += [x for x in (_block(b, media) for b in pdf.get("after") or []) if x]
        heading = next((re.sub(r"<[^>]+>", "", _text(i)) for i in items
                        if str((i.extra or {}).get("tag_type", "")).startswith("h")), sid)
        files[sid] = (heading, "\n".join(out))
    if not title:
        title = Path(source_pdf or out_path).stem
    # navigation: the PDF outline (translated), else each section's first heading
    nav = [(re.sub(r"<[^>]+>", "", html.unescape(_text(t))), (t.extra.get("pdf") or {}).get("target"),
            int((t.extra.get("pdf") or {}).get("level", 1))) for t in toc]
    nav = [(n, f"{tgt}.xhtml", lvl) for n, tgt, lvl in nav if tgt in files] or \
          [(h, f"{sid}.xhtml", 1) for sid, (h, _) in files.items()]
    cover = _cover(source_pdf)
    uid = f"urn:uuid:{uuid.uuid4()}"
    manifest, spine = [], []
    out_files: dict[str, bytes] = {}
    if cover:
        data, ext = cover
        out_files[f"OEBPS/images/cover.{ext}"] = data
        manifest.append(f'<item id="cover-img" href="images/cover.{ext}" media-type="{mimetypes.guess_type("x." + ext)[0]}" properties="cover-image"/>')
        out_files["OEBPS/cover.xhtml"] = _xhtml(title, f'<figure><img src="images/cover.{ext}" alt=""/></figure>', lang).encode()
        manifest.append('<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="cover"/>')
    for sid, (heading, body) in files.items():
        out_files[f"OEBPS/{sid}.xhtml"] = _xhtml(heading, body, lang).encode()
        manifest.append(f'<item id="{sid}" href="{sid}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="{sid}"/>')
    for src, name in media.items():
        out_files[f"OEBPS/{name}"] = Path(src).read_bytes()
        manifest.append(f'<item id="m{len(manifest)}" href="{name}" media-type="{mimetypes.guess_type(name)[0] or "image/png"}"/>')
    out_files["OEBPS/style.css"] = CSS.encode()
    manifest.append('<item id="css" href="style.css" media-type="text/css"/>')

    def ol(entries):
        """Nested <ol> from (name, href, level)."""
        h, depth = [], 0
        for name, href, lvl in entries:
            lvl = max(1, min(lvl, depth + 1))
            if lvl > depth:
                h.append("<ol>" * (lvl - depth))
            else:
                h.append("</li>" + "</ol></li>" * (depth - lvl))
            depth = lvl
            h.append(f'<li><a href="{href}">{html.escape(name)}</a>')
        h.append("</li>" + "</ol></li>" * (depth - 1) + "</ol>" if depth else "")
        return "".join(h)
    out_files["OEBPS/nav.xhtml"] = _xhtml(title, f'<nav epub:type="toc" id="toc"><h1>{html.escape(title)}</h1>{ol(nav)}</nav>', lang).encode()
    manifest.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    points = "".join(f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{html.escape(n)}</text></navLabel>'
                     f'<content src="{href}"/></navPoint>' for i, (n, href, _) in enumerate(nav, 1))
    out_files["OEBPS/toc.ncx"] = (f'<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                                  f'<head><meta name="dtb:uid" content="{uid}"/></head><docTitle><text>{html.escape(title)}</text></docTitle>'
                                  f'<navMap>{points}</navMap></ncx>\n').encode()
    manifest.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    out_files["OEBPS/content.opf"] = (
        f'<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">{uid}</dc:identifier>'
        f'<dc:title>{html.escape(title)}</dc:title><dc:language>{lang}</dc:language>'
        + (f'<dc:creator>{html.escape(author)}</dc:creator>' if author else "")
        + '<meta property="dcterms:modified">2000-01-01T00:00:00Z</meta></metadata>'
        f'<manifest>{"".join(manifest)}</manifest><spine toc="ncx">{"".join(spine)}</spine></package>\n').encode()
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with ZipFile(out_path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>\n',
                   compress_type=ZIP_DEFLATED)
        for n, b in out_files.items():
            z.writestr(n, b, compress_type=ZIP_DEFLATED)
    return str(out_path)


def pdf_metadata(source_pdf: str) -> dict:
    try:
        import pymupdf
        return pymupdf.open(source_pdf).metadata or {}
    except Exception:
        return {}

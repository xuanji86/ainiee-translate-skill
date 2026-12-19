"""String helpers shared across the pipeline. Mirrors the proven logic in the
ainiee-cache-fix skill (apostrophe normalization + Latin-only boundaries)."""
import glob
import os
import re
import shutil
import time

_APOS = {"'": "'", "ʼ": "'", "＇": "'", "’": "'"}
_CJK = re.compile(r"[一-鿿]")


def backup_file(path: str, keep: int | None = None) -> str:
    """Timestamped copy alongside the original: path.bak.YYYYMMDD_HHMMSS.

    Only the newest `keep` auto-backups are retained (default: env
    AINIEE_BACKUP_KEEP, else 10; 0 = unlimited). Files with other suffixes
    (e.g. hand-made cache.json.pre_xxx) are never touched."""
    dst = f"{path}.bak.{time.strftime('%Y%m%d_%H%M%S')}"
    n = 0
    while os.path.exists(dst if n == 0 else f"{dst}_{n}"):   # two writes in one second
        n += 1
    if n:
        dst = f"{dst}_{n}"
    shutil.copy2(path, dst)
    if keep is None:
        try:
            keep = int(os.environ.get("AINIEE_BACKUP_KEEP", "10") or 0)
        except ValueError:
            keep = 10
    if keep > 0:
        baks = sorted(glob.glob(glob.escape(path) + ".bak.*"))
        for old in baks[:-keep]:
            try:
                os.remove(old)
            except OSError:
                pass
    return dst


def normalize_apostrophes(text: str) -> str:
    for src, dst in _APOS.items():
        text = text.replace(src, dst)
    return text


def latin_boundary_search(term: str, text: str):
    """Find `term` not flanked by Latin letters. Correct in mixed CJK/Latin text
    where \\b is unreliable (CJK counts as a word char under Unicode)."""
    t = normalize_apostrophes(term)
    h = normalize_apostrophes(text)
    return re.search(rf"(?<![A-Za-z]){re.escape(t)}(?![A-Za-z])", h)


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


# ------------------------------------------------------------ glossary names ----
def character_names(c: dict, recognition: bool = True) -> list[str]:
    """Every source form that names this character: canonical, render, `aliases` (accepted —
    may appear in the translation) and, with `recognition`, `recognition_only` (recognized in the
    source but never to be written: the translation uses `render` instead)."""
    names = [c.get("canonical"), c.get("render")] + list(c.get("aliases") or [])
    if recognition:
        names += list(c.get("recognition_only") or [])
    return [n for n in dict.fromkeys(names) if n]


def term_sources(t: dict) -> list[str]:
    """`src` plus the term's `aliases` (other source spellings that take the same `dst`)."""
    return [s for s in dict.fromkeys([t.get("src")] + list(t.get("aliases") or [])) if s]


def slug_id(prefix: str, text: str, taken: set) -> str:
    """Stable glossary id `<prefix>.<slug>`, unique within `taken` (which it extends)."""
    base = re.sub(r"[^a-z0-9]+", "-", normalize_apostrophes(text or "").lower()).strip("-") or "x"
    cand, n = f"{prefix}.{base}", 2
    while cand in taken:
        cand, n = f"{prefix}.{base}-{n}", n + 1
    taken.add(cand)
    return cand

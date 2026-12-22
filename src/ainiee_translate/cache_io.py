"""Read/write our own cache.json (a CacheProject serialized with msgspec), and
iterate / mutate items by translation status. The CacheProject / CacheItem types
are vendored from AiNiee under _vendor/ — no external AiNiee repo required.

Write path guarantees (apply_writeback): advisory file lock (so a stray
concurrent writer serializes instead of clobbering), O(1) item lookup, gate
checks before mutation, timestamped backup + atomic save (tmp + os.replace)
only when something actually changed."""
import json
import os
import types
from contextlib import contextmanager
from dataclasses import dataclass, field

import msgspec
from . import helpers
from ._vendor.ModuleFolders.Service.Cache.CacheProject import CacheProject, CacheProjectStatistics
from ._vendor.ModuleFolders.Service.Cache.CacheItem import CacheItem, TranslationStatus


def _m():
    """Back-compat shim: callers used to get these types from ainiee_lib.load()."""
    return types.SimpleNamespace(
        CacheProject=CacheProject, CacheItem=CacheItem,
        CacheProjectStatistics=CacheProjectStatistics, TranslationStatus=TranslationStatus)


def save_cache(project, path: str) -> None:
    """Atomic: encode to a sibling temp file, then os.replace over the target,
    so a crash mid-write never leaves a truncated cache.json."""
    # Ensure stats_data is never null (its field type is non-Optional in msgspec eyes)
    if project.stats_data is None:
        project.stats_data = CacheProjectStatistics()
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "wb") as w:
            w.write(msgspec.json.encode(project))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def load_cache(path: str):
    with open(path, "rb") as r:
        content_bytes = r.read()
    try:
        return msgspec.json.decode(content_bytes, type=CacheProject)
    except msgspec.ValidationError:
        # CacheItem has nullable-but-non-Optional fields (text_to_detect, translated_text);
        # fall back to CacheProject.from_dict exactly as AiNiee's CacheManager does.
        content = json.loads(content_bytes.decode("utf-8"))
        return CacheProject.from_dict(content)


def iter_items(project):
    for cache_file in project.files.values():
        for item in cache_file.items:
            yield item


def index_items(project) -> dict[int, CacheItem]:
    return {it.text_index: it for it in iter_items(project)}


def _iter_by_status(project, status):
    for item in iter_items(project):
        if item.translation_status == status and (item.source_text or "").strip():
            yield item


def iter_untranslated(project):
    return _iter_by_status(project, TranslationStatus.UNTRANSLATED)


def iter_translated_unpolished(project):
    """Items eligible for a polish pass (and resume): status == TRANSLATED."""
    return _iter_by_status(project, TranslationStatus.TRANSLATED)


def _set(project, text_index: int, text: str, status) -> bool:
    item = index_items(project).get(text_index)
    if item is None:
        return False
    item.translated_text = text
    item.translation_status = status
    return True


def set_translation(project, text_index: int, translated_text: str) -> bool:
    return _set(project, text_index, translated_text, TranslationStatus.TRANSLATED)


def set_polish(project, text_index: int, polished_text: str) -> bool:
    """Overwrite translated_text with the polished text and mark POLISHED
    (mirrors AiNiee's PolisherTask; export reads final_text == translated_text)."""
    return _set(project, text_index, polished_text, TranslationStatus.POLISHED)


@contextmanager
def locked(cache_path: str):
    """Exclusive advisory lock on <cache>.lock for the duration of a write.
    A second writer blocks until the first finishes instead of racing on the
    read-modify-write. No-op where fcntl is unavailable (Windows)."""
    try:
        import fcntl
    except ImportError:          # pragma: no cover
        yield
        return
    with open(cache_path + ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@dataclass
class WriteResult:
    total: int = 0
    applied: int = 0
    rejected: list = field(default_factory=list)   # [{"text_index", "reason"}]
    warnings: dict = field(default_factory=dict)   # soft-lint category -> count (applied items)
    changes: list = field(default_factory=list)    # [{"text_index", "before", "after", "reason"}] text actually changed
    already: list = field(default_factory=list)    # [{"text_index", "reason"}] patches whose new text was there already

    def summary(self, verb: str = "applied") -> str:
        s = f"{verb} {self.applied} of {self.total}"
        if self.rejected:
            s += f"; rejected {len(self.rejected)}"
        return s


def replace_once(text: str, old: str, new: str) -> tuple[str, str]:
    """The one way a fix lands on a segment that earlier fixes may have changed. -> (text, why); why:
      ""                    replaced
      already_there         every `old` left is inside a `new` (王室规程 in 《王室规程》): nothing to do
      patch_not_found       `old` is gone
      patch_ambiguous(n)    `old` occurs n times
      nested_title          it would put 《》 directly inside 《》
    Whenever `why` is set the text comes back unchanged."""
    n = text.count(old) if old else 0
    if not n:
        return text, "patch_not_found"
    if old != new and old in new and old not in text.replace(new, "\0"):
        return text, "already_there"
    if n > 1:
        return text, f"patch_ambiguous({n})"
    out = text.replace(old, new, 1)
    if any(out.count(x) > text.count(x) for x in ("《《", "》》")):
        return text, "nested_title"
    return out, ""


def apply_writeback(cache_path: str, items: list[dict], status, get_text,
                    check=None, force: bool = False, guard=None) -> WriteResult:
    """Lock → load → for each item: gate → mutate → (if anything changed) backup → atomic save.
    A write the gate rejected in full, or one that changes nothing, leaves the cache and its
    backups alone — so retrying a bad file cannot rotate the real restore points away.

    `status` None keeps each segment's status (TRANSLATED stays, POLISHED stays; an
    untranslated/excluded one becomes TRANSLATED) — so one write path serves both.
    A row may carry `patches: [[old, new], …]` instead of full text: they are applied to the
    segment's current text in order (see `replace_once`; one that does not fit rejects the row).
    Several rows may patch the same segment: each lands on what the rows before it left.
    `check(cache_item, text) -> (hard: list[str], soft: list[str])` is the write
    gate: any hard reason rejects the item (unless force=True); soft reasons are
    tallied into WriteResult.warnings. Unknown text_index is always rejected.
    `guard(cache_item, text) -> reason | None` rejects regardless of `force` (state checks
    such as "already translated" or "brings back a protected fix", not lint)."""
    res = WriteResult(total=len(items))
    with locked(cache_path):
        project = load_cache(cache_path)
        idx = index_items(project)
        dirty = False
        for it in items:
            ti = int(it["text_index"])
            item = idx.get(ti)
            if item is None:
                res.rejected.append({"text_index": ti, "reason": "unknown_index"})
                continue
            if "patches" in it:
                text, bad = item.translated_text or "", ""
                for old, new in it["patches"]:
                    text, why = replace_once(text, old, new)
                    if why:
                        why = f"{why} {str(it['id']) + ' ' if it.get('id') else ''}{old!r} -> {new!r}"
                        if why.startswith("already_there"):
                            res.already.append({"text_index": ti, "reason": why})
                        else:
                            bad = why
                            break
                if bad:
                    res.rejected.append({"text_index": ti, "reason": bad})
                    continue
            else:
                text = get_text(it)
            why = guard(item, text) if guard is not None else None
            if why:
                res.rejected.append({"text_index": ti, "reason": why})
                continue
            if check is not None:
                hard, soft = check(item, text)
                if hard and not force:
                    res.rejected.append({"text_index": ti, "reason": ",".join(hard)})
                    continue
                for c in soft:
                    res.warnings[c] = res.warnings.get(c, 0) + 1
            if text != (item.translated_text or ""):
                res.changes.append({"text_index": ti, "before": item.translated_text or "", "after": text,
                                    "reason": it.get("reason")})
            was = (item.translated_text, item.translation_status)
            item.translated_text = text
            if status is None:
                if item.translation_status not in (TranslationStatus.TRANSLATED, TranslationStatus.POLISHED):
                    item.translation_status = TranslationStatus.TRANSLATED
            else:
                item.translation_status = status
            dirty = dirty or was != (item.translated_text, item.translation_status)
            res.applied += 1
        if dirty:
            helpers.backup_file(cache_path)     # the file on disk is still the pre-write state
            save_cache(project, cache_path)
    _log_event(cache_path, {"event": "write", "status": None if status is None else int(status),
                            "applied": res.applied, "rejected": len(res.rejected), "total": res.total})
    return res


def _log_event(cache_path: str, event: dict) -> None:
    """Append one line to <work>/progress.jsonl so `progress` can show write-back history."""
    import time
    path = os.path.join(os.path.dirname(os.path.abspath(cache_path)), "progress.jsonl")
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), **event}, ensure_ascii=False) + "\n")
    except OSError:
        pass

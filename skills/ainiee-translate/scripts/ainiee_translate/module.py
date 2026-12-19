"""Translation modules: reusable per-task bundles (prompts + glossary + style).

A module is a folder under the modules root (default ~/.ainiee-translate/modules/,
overridable via $AINIEE_TRANSLATE_HOME) containing module.json + translate_prompt.md
[+ polish_prompt.md, glossary.locked.json, style.md, examples.json, authors/].

`load` copies a module's files into a project's work/ dir under the names the
rest of the pipeline already consumes (glossary.locked.json, user_prompt.md,
polish_prompt.md), so the existing linear workflow is unchanged. An empty module file (blank
prompt, glossary with no entries) never replaces a non-empty project file.

A module may also carry author profiles: authors/index.json lists {slug, names}, authors/<slug>.md
is the profile. `load` picks the profile whose names match the source epub's dc:creator (or
--author) and copies it to work/AUTHOR_STYLE.md, which bundles and reviewers then read.
"""
import argparse
import html
import json
import os
import re
import shutil
import zipfile
import sys
import time

from . import helpers

SCHEMA_VERSION = 1

# Module-relative filenames (the on-disk schema), defined once to avoid drift
# between write_module_json (which records them) and load_module (which copies them).
TRANSLATE_PROMPT = "translate_prompt.md"
POLISH_PROMPT = "polish_prompt.md"
GLOSSARY_LOCKED = "glossary.locked.json"
STYLE = "style.md"
EXAMPLES = "examples.json"
AUTHORS_INDEX = os.path.join("authors", "index.json")
# Name the translate step consumes inside a project's work/ dir
WORK_USER_PROMPT = "user_prompt.md"
WORK_AUTHOR_STYLE = "AUTHOR_STYLE.md"


def home() -> str:
    return os.environ.get("AINIEE_TRANSLATE_HOME", os.path.expanduser("~/.ainiee-translate"))


def modules_root() -> str:
    return os.path.join(home(), "modules")


def module_dir(name: str) -> str:
    return os.path.join(modules_root(), name)


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def list_modules() -> list[dict]:
    root = modules_root()
    active = (_read_json(os.path.join(home(), "active.json"), {}) or {}).get("active_module")
    out = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            mj = _read_json(os.path.join(root, name, "module.json"))
            if mj is None:
                continue
            out.append({"name": name, "title": mj.get("title", name),
                        "source_language": mj.get("source_language", ""),
                        "target_language": mj.get("target_language", ""),
                        "has_polish": not _blank(os.path.join(root, name, POLISH_PROMPT)),
                        "active": name == active})
    return out


def show_module(name: str) -> dict:
    d = module_dir(name)
    if not os.path.isdir(d):
        raise FileNotFoundError(f"module not found: {name}")
    mj = _read_json(os.path.join(d, "module.json"), {}) or {}
    locked = _read_json(os.path.join(d, GLOSSARY_LOCKED), {}) or {}
    files = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    return {"name": name, "module": mj, "files": files,
            "terms": len(locked.get("terms", [])),
            "characters": len(locked.get("characters", [])),
            "non_translate": len(locked.get("non_translate", []))}


def create_module(name: str, source_language="", target_language="", title="") -> str:
    d = module_dir(name)
    os.makedirs(d, exist_ok=True)
    mj_path = os.path.join(d, "module.json")
    if not os.path.exists(mj_path):
        write_module_json(d, name, source_language=source_language,
                          target_language=target_language, title=title or name,
                          origin={"type": "manual"})
    for fn in (TRANSLATE_PROMPT, POLISH_PROMPT, STYLE):
        p = os.path.join(d, fn)
        if not os.path.exists(p):
            open(p, "w", encoding="utf-8").close()
    gl = os.path.join(d, GLOSSARY_LOCKED)
    if not os.path.exists(gl):
        with open(gl, "w", encoding="utf-8") as f:
            json.dump({"characters": [], "terms": [], "non_translate": []}, f, ensure_ascii=False, indent=2)
    return d


def write_module_json(d: str, name: str, *, source_language="", target_language="",
                      title="", switches=None, origin=None) -> None:
    mj = {"schema_version": SCHEMA_VERSION, "name": name, "title": title or name,
          "source_language": source_language, "target_language": target_language,
          "translate_prompt": TRANSLATE_PROMPT, "polish_prompt": POLISH_PROMPT,
          "glossary_locked": GLOSSARY_LOCKED, "style": STYLE,
          "examples": EXAMPLES, "switches": switches or {},
          "origin": origin or {"type": "manual"}}
    with open(os.path.join(d, "module.json"), "w", encoding="utf-8") as f:
        json.dump(mj, f, ensure_ascii=False, indent=2)


_GLOSSARY_KEYS = {"characters": ("render", "name"), "terms": ("src",), "non_translate": ("marker",)}


def _blank(path: str) -> bool:
    """Missing, whitespace-only, or (a glossary) all three lists empty."""
    if not os.path.exists(path):
        return True
    if path.endswith(".json"):
        d = _read_json(path, {}) or {}
        return not any(d.get(k) for k in _GLOSSARY_KEYS)
    with open(path, encoding="utf-8") as f:
        return not f.read().strip()


def _entries(path: str) -> set:
    d = _read_json(path, {}) or {}
    return {(k, next((e.get(f) for f in fs if e.get(f)), None) or json.dumps(e, sort_keys=True))
            for k, fs in _GLOSSARY_KEYS.items() for e in d.get(k) or [] if isinstance(e, dict)}


def _copy_in(src: str, dst: str) -> bool:
    if not os.path.exists(src):
        return False
    if _blank(src) and not _blank(dst):
        print(f"kept project's {os.path.basename(dst)}: the module's {os.path.basename(src)} is empty",
              file=sys.stderr)
        return False
    if os.path.exists(dst):
        if dst.endswith(".json"):
            lost = len(_entries(dst) - _entries(src))
            if lost:
                print(f"warning: the project's {os.path.basename(dst)} has {lost} entr{'y' if lost == 1 else 'ies'} "
                      "the module's does not; replaced anyway (backup kept)", file=sys.stderr)
        helpers.backup_file(dst)
    shutil.copy2(src, dst)
    return True


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def epub_creators(path: str) -> list[str]:
    """dc:creator values of an epub ([] if it is not a readable epub)."""
    try:
        with zipfile.ZipFile(path) as z:
            c = z.read("META-INF/container.xml").decode("utf-8", "ignore")
            opf = z.read(re.search(r'full-path="([^"]+)"', c).group(1)).decode("utf-8", "ignore")
    except (OSError, KeyError, AttributeError, zipfile.BadZipFile):
        return []
    # XML text ("Martin &amp; Mangels"), one element may hold several co-authors
    return [n for t in re.findall(r"<dc:creator[^>]*>([^<]+)</dc:creator>", opf)
            for n in (re.sub(r"\s+", " ", x).strip(" ;,")
                      for x in re.split(r"\s*(?:&|,|\band\b)\s*", html.unescape(t))) if n]


def _source_epub(work: str) -> str | None:
    """The epub the project was parsed from (cache.json's input_path), read from the file's head."""
    try:
        with open(os.path.join(work, "work", "cache.json"), encoding="utf-8") as f:
            head = f.read(65536)
    except OSError:
        return None
    m = re.search(r'"input_path"\s*:\s*("(?:[^"\\]|\\.)*")', head)
    p = os.path.expanduser(json.loads(m.group(1))) if m else ""
    if p and not os.path.isabs(p):
        # relative to wherever parse ran: the project dir or one of its ancestors
        here = os.path.abspath(work)
        while not os.path.exists(os.path.join(here, p)) and os.path.dirname(here) != here:
            here = os.path.dirname(here)
        p = os.path.join(here, p)
    if os.path.isdir(p):
        eps = [os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(".epub")]
        p = eps[0] if len(eps) == 1 else ""
    return p if p.lower().endswith(".epub") and os.path.isfile(p) else None


def resolve_author(d: str, work: str | None, author: str | None = None):
    """-> (index entry or None, what it was matched from). None when the module has no authors/."""
    idx = _read_json(os.path.join(d, AUTHORS_INDEX))
    if not idx:
        return None, None
    entries = idx.get("authors") or []
    keys = lambda e: {_norm(e["slug"])} | {_norm(n) for n in e.get("names") or []}
    if author:
        hit = [e for e in entries if _norm(author) in keys(e)]
        if not hit:
            raise FileNotFoundError(f"no author profile matches {author!r}; known: "
                                    + ", ".join(e["slug"] for e in entries))
        return hit[0], f"--author {author}"
    ep = _source_epub(work) if work else None
    names = epub_creators(ep) if ep else []
    hit = [e for e in entries if any(_norm(n) in keys(e) for n in names)]
    if len(hit) > 1:
        print("warning: several author profiles match " + ", ".join(names) + "; using "
              + hit[0]["slug"] + " (pass --author to choose)", file=sys.stderr)
    return (hit[0] if hit else None), ("epub creator: " + ", ".join(names) if names else "no epub creator found")


def _merge_lint(mdir: str, wdir: str) -> int:
    """module.json "lint" ([{name, re, msg}]) -> the book's work/decisions.json, where audit and batch
    apply read them as warnings. A book rule with the same name wins (a book may tighten or relax one).
    -> rules added."""
    mj = os.path.join(mdir, "module.json")
    if not os.path.exists(mj):
        return 0
    with open(mj, encoding="utf-8") as f:
        rules = json.load(f).get("lint") or []
    if not rules:
        return 0
    for r in rules:
        re.compile(r["re"])   # a broken module rule must fail here, not in every later audit
    from . import state
    cache = os.path.join(wdir, "cache.json")
    d = state.load(cache)
    have = {x["name"] for x in d.get("lint", [])}
    new = [{"name": r["name"], "re": r["re"], "msg": r.get("msg", ""), "from": "module"} for r in rules if r["name"] not in have]
    if new:
        d["lint"] = list(d.get("lint", [])) + new
        state.save(cache, d)
    return len(new)


def load_module(name: str, work: str | None = None, author: str | None = None) -> dict:
    d = module_dir(name)
    if not os.path.isdir(d):
        raise FileNotFoundError(f"module not found: {name}")
    os.makedirs(home(), exist_ok=True)
    with open(os.path.join(home(), "active.json"), "w", encoding="utf-8") as f:
        json.dump({"active_module": name}, f, ensure_ascii=False, indent=2)
    copied = []
    if work:
        wdir = os.path.join(work, "work")
        os.makedirs(wdir, exist_ok=True)
        # module file -> name the existing pipeline steps consume in work/
        mapping = {GLOSSARY_LOCKED: GLOSSARY_LOCKED,
                   TRANSLATE_PROMPT: WORK_USER_PROMPT,
                   POLISH_PROMPT: POLISH_PROMPT}
        for src_name, dst_name in mapping.items():
            if _copy_in(os.path.join(d, src_name), os.path.join(wdir, dst_name)):
                copied.append(dst_name)
        entry, why = resolve_author(d, work, author)
        if entry:
            if _copy_in(os.path.join(d, "authors", entry["slug"] + ".md"), os.path.join(wdir, WORK_AUTHOR_STYLE)):
                copied.append(WORK_AUTHOR_STYLE)
            print(f"author: {entry['slug']} ({why}) -> work/{WORK_AUTHOR_STYLE}", file=sys.stderr)
        elif why:
            stale = " (the project's existing AUTHOR_STYLE.md was left as is)" \
                if os.path.exists(os.path.join(wdir, WORK_AUTHOR_STYLE)) else ""
            print(f"warning: no author profile matched ({why}){stale}. Pass --author <slug>, or build a profile: "
                  f"{os.path.join(d, 'authors', 'README.md')}", file=sys.stderr)
        n_lint = _merge_lint(d, wdir)
        if n_lint:
            copied.append(f"decisions.json (+{n_lint} lint rule(s))")
        with open(os.path.join(wdir, "active_module.json"), "w", encoding="utf-8") as f:
            json.dump({"module": name, "module_dir": d, "author": entry["slug"] if entry else None,
                       "loaded_at": time.strftime("%Y-%m-%d %H:%M:%S")}, f, ensure_ascii=False, indent=2)
        return {"module": name, "module_dir": d, "work": work, "copied": copied,
                "author": entry["slug"] if entry else None}
    return {"module": name, "module_dir": d, "work": work, "copied": copied}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Manage ainiee-translate modules")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    show = sub.add_parser("show")
    show.add_argument("name")
    create = sub.add_parser("create")
    create.add_argument("name")
    create.add_argument("--source-language", default="")
    create.add_argument("--target-language", default="")
    create.add_argument("--title", default="")
    load = sub.add_parser("load")
    load.add_argument("name")
    load.add_argument("--work", default=None)
    load.add_argument("--author", default=None, help="author profile slug or name (default: match the source epub's creator)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            print(json.dumps(list_modules(), ensure_ascii=False, indent=2))
        elif a.cmd == "show":
            print(json.dumps(show_module(a.name), ensure_ascii=False, indent=2))
        elif a.cmd == "create":
            d = create_module(a.name, a.source_language, a.target_language, a.title)
            print(f"created module -> {d}")
        elif a.cmd == "load":
            r = load_module(a.name, a.work, a.author)
            print(json.dumps(r, ensure_ascii=False))
    except (FileNotFoundError, OSError) as e:
        ap.error(str(e))


if __name__ == "__main__":
    main()

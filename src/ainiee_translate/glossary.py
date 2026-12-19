"""Locked glossary tooling.

  build          seed (AiNiee public table + optional analysis cache) -> locked table
  filter         subset of a locked table that actually occurs in given source files
                 (what a parallel subagent needs to read: ~10% of the table, not 66 KB)
  lint           structural problems that cause verify false positives / merged people
  merge-newterms fold the newterms_N.txt files parallel agents emit into the table;
                 a line is `src` (kept verbatim) or `src<TAB>dst` / `src => dst` / `src -> dst`
                 (the rendering the group chose). A src that two groups rendered differently, or
                 that a group rendered differently from the table, is a CONFLICT: listed, not
                 merged — settle it before writing the groups back.
"""
import argparse
import json
import os
import re
import sys

from . import glossary_seed, glossary_clean
from .glossary_clean import _HON_BARE
from .helpers import normalize_apostrophes, backup_file, character_names, term_sources, slug_id
from .verify import split_dst


# ---------------------------------------------------------------- build ----
def _annotate_terms(terms: list[dict]) -> list[dict]:
    """Mark a term `keep_source` (leave it untranslated) when its translation
    is absent or equals its source. Language-agnostic — works for any
    source/target pair, not just English→Chinese."""
    result = []
    for t in terms:
        t = dict(t)
        src = normalize_apostrophes(str(t.get("src", ""))).strip()
        dst = normalize_apostrophes(str(t.get("dst", ""))).strip()
        if not dst or dst == src:
            t["keep_source"] = True
        result.append(t)
    return result


def build_locked(seed: dict) -> dict:
    locked = {
        "characters": glossary_clean.clean_characters(seed.get("characters", [])),
        "terms": _annotate_terms(seed.get("terms", [])),
        "non_translate": seed.get("non_translate", []),
    }
    assign_ids(locked)
    return locked


def assign_ids(locked: dict) -> int:
    """Give every character/term without one a stable `id` (`c.<slug>` / `t.<slug>`); existing ids
    are kept. Reviews and decisions can then point at an entry even after its src or dst changes.
    -> how many were added."""
    taken = {e["id"] for g in ("characters", "terms") for e in locked.get(g, []) or [] if e.get("id")}
    n = 0
    for group, prefix, key in (("characters", "c", "canonical"), ("terms", "t", "src")):
        for e in locked.get(group, []) or []:
            if not e.get("id"):
                e["id"] = slug_id(prefix, e.get(key) or e.get("render") or "", taken)
                n += 1
    return n


def write_locked(locked: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(locked, f, ensure_ascii=False, indent=2)


def load_locked(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------- filter ----
def _present(term: str, corpus_lower: str, plural: bool = False) -> bool:
    """`plural`: also as a plural -s/-es — the word forms verify's term check accepts, so a term the
    group only uses in the plural still reaches the agent (and is not a term_missing afterwards)."""
    t = normalize_apostrophes(term or "").lower().strip()
    return bool(t) and re.search(rf"(?<![a-z]){re.escape(t)}{'(?:e?s)?' if plural else ''}(?![a-z])",
                                 corpus_lower) is not None


def filter_locked(locked: dict, texts: list[str]) -> dict:
    """Keep only characters/terms whose name (any alias) or `src` occurs in `texts`.
    non_translate markers are always kept. Adds a `_meta` block with the counts."""
    corpus = normalize_apostrophes("\n".join(texts)).lower()
    chars = [c for c in locked.get("characters", [])
             if any(_present(n, corpus)
                    for n in character_names(c))]
    terms = [t for t in locked.get("terms", [])   # a lower-case (common-noun) src matches its plural, as in verify
             if any(_present(s, corpus, plural=s == s.lower()) for s in term_sources(t))]
    return {
        "characters": chars,
        "terms": terms,
        "non_translate": locked.get("non_translate", []),
        "_meta": {"filtered": True,
                  "kept": {"characters": len(chars), "terms": len(terms)},
                  "total": {"characters": len(locked.get("characters", [])),
                            "terms": len(locked.get("terms", []))}},
    }


def _texts_from_files(paths: list[str]) -> list[str]:
    texts = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("items", []) if isinstance(data, dict) else data
        texts.extend((r.get("source_text") or "") for r in rows if isinstance(r, dict))
    return texts


# ----------------------------------------------------------------- lint ----
def lint_locked(locked: dict) -> list[dict]:
    issues = []
    chars = locked.get("characters", []) or []
    terms = locked.get("terms", []) or []
    owner: dict[str, str] = {}
    term_srcs = {normalize_apostrophes(t.get("src") or "").lower() for t in terms}
    # A leading token that prefixes the bare name of >= 2 different people is a title,
    # not a given name ("Prior Aldous" / "Prior Benedek"); so is one that is itself a term.
    lead_count: dict[str, set] = {}
    for c in chars:
        canon_l = normalize_apostrophes(c.get("canonical") or "").lower()
        for n in [c.get("canonical"), c.get("render")] + list(c.get("aliases") or []):
            toks = normalize_apostrophes(n or "").split()
            if len(toks) >= 2 and " ".join(t.lower() for t in toks[1:]) == canon_l:
                lead_count.setdefault(toks[0].lower(), set()).add(canon_l)
    notes = {c.get("canonical") or c.get("render") or "": (c.get("note") or "").strip() for c in chars}
    for c in chars:
        canon = c.get("canonical") or c.get("render") or ""
        if not (c.get("render") or "").strip():
            issues.append({"kind": "character_missing_render", "character": canon})
        canon_toks = normalize_apostrophes(canon).lower().split()
        render = c.get("render") or ""
        # A render that is just the tail of the canonical ("Williams" for "Valeria Williams")
        # is how the book refers to the person, not a competing name — two people sharing a
        # surname may legitimately both render as it (shared_surname already flags them).
        render_is_surname = (normalize_apostrophes(render).lower().split() == canon_toks[-len(render.split()):]
                             if render.split() else False)
        for n in [c.get("canonical")] + ([] if render_is_surname else [render]) + list(c.get("aliases") or []):
            if not n:
                continue
            toks = normalize_apostrophes(n).split()
            lead = toks[0].lower() if toks else ""
            titled = (len(toks) >= 2 and [t.lower() for t in toks[1:]] == canon_toks
                      and (lead in term_srcs or len(lead_count.get(lead, ())) >= 2))
            if toks and (toks[0].rstrip(".") in _HON_BARE or titled):
                issues.append({"kind": "alias_has_title", "character": canon, "alias": n,
                               "hint": "verify demands aliases verbatim; a title that gets translated "
                                       "makes this alias false-positive on every hit"})
            key = normalize_apostrophes(n).lower()
            if key in owner and owner[key] != canon and not (notes.get(owner[key]) and (c.get("note") or "").strip()):
                issues.append({"kind": "alias_collides", "alias": n, "characters": [owner[key], canon],
                               "hint": "two people share this form: if that is right, give both a `note` "
                                       "that tells them apart; otherwise drop the wrong alias"})
            owner.setdefault(key, canon)
        accepted = {normalize_apostrophes(n).lower() for n in [c.get("canonical"), render] + list(c.get("aliases") or []) if n}
        for n in c.get("recognition_only") or []:
            key = normalize_apostrophes(n).lower()
            if key in accepted:
                issues.append({"kind": "recognition_only_also_accepted", "character": canon, "alias": n})
            elif key in owner and owner[key] != canon and not (notes.get(owner[key]) and (c.get("note") or "").strip()):
                issues.append({"kind": "alias_collides", "alias": n, "characters": [owner[key], canon]})
            owner.setdefault(key, canon)
    by_last: dict[str, list[str]] = {}
    for c in chars:
        toks = normalize_apostrophes(c.get("canonical") or "").split()
        if len(toks) >= 2:
            by_last.setdefault(toks[-1].lower(), []).append(c["canonical"])
    for last, cs in by_last.items():
        if len(cs) > 1:
            issues.append({"kind": "shared_surname", "surname": last, "characters": cs,
                           "hint": "check no alias was merged across these people"})
    by_src: dict[str, list[dict]] = {}
    for t in terms:
        src = normalize_apostrophes(t.get("src") or "").lower().strip()
        if not src:
            issues.append({"kind": "term_missing_src", "term": t})
            continue
        for s in term_sources(t):
            by_src.setdefault(normalize_apostrophes(s).lower().strip(), []).append(t)
        if not (t.get("dst") or "").strip() and not t.get("keep_source"):
            issues.append({"kind": "term_missing_dst", "src": t.get("src")})
    for src, ts in by_src.items():   # homonyms are fine when each entry says which sense it is
        if len(ts) > 1 and not all((t.get("note") or "").strip() for t in ts):
            issues.append({"kind": "duplicate_term", "src": ts[0].get("src"), "dst": [t.get("dst") for t in ts],
                           "hint": "if these are different senses, give each a `note` that tells them apart; "
                                   "otherwise keep one entry"})
    ids: dict[str, int] = {}
    for e in chars + terms:
        if e.get("id"):
            ids[e["id"]] = ids.get(e["id"], 0) + 1
    issues += [{"kind": "duplicate_id", "id": i, "count": n} for i, n in ids.items() if n > 1]
    return issues


# ------------------------------------------------------- merge-newterms ----
def _known(locked: dict) -> set[str]:
    from .scan import _glossary_known
    return _glossary_known(locked)


_NEWTERM_SEP = re.compile(r"=>|->|→")


def parse_newterm(line: str) -> tuple[str, str] | None:
    """`src`, `src<TAB>dst`, `src => dst` or `src -> dst` -> (src, dst); dst == src means kept verbatim."""
    line = line.strip().strip(",;")
    if not line or line.startswith("#"):
        return None
    # TAB is the format the bundle asks for: it wins, so an arrow inside the term ("Type->B rifle") stays
    src, dst = ((line.split("\t", 1) if "\t" in line else _NEWTERM_SEP.split(line, 1)) + [""])[:2]
    src, dst = src.strip(), dst.strip() or src.strip()
    return (src, dst) if src else None


def _src_key(src: str) -> str:
    return normalize_apostrophes(src).lower().strip()


def _rendering_key(src: str, dst: str) -> str:
    """'' = kept verbatim, whatever its case ("airship" and "Airship" are the same choice)."""
    d = normalize_apostrophes(dst).strip()
    return "" if d.lower() == _src_key(src) else d


def _table_renderings(locked: dict) -> dict[str, dict[str, str]]:
    """src key -> {rendering key: as the table writes it}: a name/alias is kept verbatim, a term has
    its `dst` (each "a/b" alternative) or is kept verbatim (keep_source / no dst)."""
    out: dict[str, dict[str, str]] = {}
    for c in locked.get("characters", []) or []:
        for n in character_names(c):
            if n:
                out.setdefault(_src_key(n), {})[""] = n
    for t in locked.get("terms", []) or []:
        src = t.get("src") or ""
        if src:
            alts = split_dst(t.get("dst") or "") if not t.get("keep_source") else []
            for d in alts or [src]:
                out.setdefault(_src_key(src), {})[_rendering_key(src, d)] = d
    return out


def newterm_conflicts(per_file: dict[str, list[tuple[str, str]]],
                      locked: dict | None = None) -> dict[str, dict[str, list[str]]]:
    """src -> {dst: [files…]} for every src that two groups rendered differently, or — with `locked` —
    that a group rendered differently from the table (its rendering is listed under "table")."""
    seen: dict[str, dict[str, tuple[str, list[str]]]] = {}
    for f, pairs in per_file.items():
        for src, dst in pairs:
            seen.setdefault(_src_key(src), {}).setdefault(_rendering_key(src, dst), (dst, []))[1].append(f)
    table = _table_renderings(locked or {})
    out = {}
    for k, v in seen.items():
        have = table.get(k)
        if (len(v) > 1) if have is None else any(rk not in have for rk in v):
            out[k] = {d: fs for d, fs in v.values()}
            out[k].update({d: ["table"] for rk, d in (have or {}).items() if rk not in v})
    return out


def merge_newterms(locked: dict, names: list, category: str = "new") -> tuple[list[str], list[str]]:
    """Add each new term unless already known (any character name/alias or term src,
    apostrophe- and case-insensitive). `names`: plain strings (kept verbatim) or (src, dst) pairs."""
    known = _known(locked)
    added, skipped = [], []
    for raw in names:
        pair = parse_newterm(raw) if isinstance(raw, str) else tuple(raw)
        if not pair:
            continue
        src, dst = pair
        k = normalize_apostrophes(src).lower()
        if k in known:
            skipped.append(src)
            continue
        known.add(k)
        keep = normalize_apostrophes(dst) == normalize_apostrophes(src)
        taken = {e["id"] for g in ("characters", "terms") for e in locked.get(g, []) or [] if e.get("id")}
        locked.setdefault("terms", []).append(
            {"id": slug_id("t", src, taken), "src": src, "dst": dst, "keep_source": keep, "category": category,
             "note": "auto: " + ("kept verbatim" if keep else "rendering chosen") + " by a parallel agent; review"})
        added.append(src if keep else f"{src} -> {dst}")
    return added, skipped


# ------------------------------------------------------------------ CLI ----
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].startswith("-"):          # legacy: glossary --config … --out …
        argv = ["build"] + argv
    ap = argparse.ArgumentParser(description="Locked glossary: build / filter / lint / merge-newterms")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="seed -> locked table")
    b.add_argument("--config", required=True)
    b.add_argument("--analysis", default=None)
    b.add_argument("--out", required=True)

    f = sub.add_parser("filter", help="subset that occurs in the given grp_*_src.json files")
    f.add_argument("--locked", required=True)
    f.add_argument("--for", dest="sources", nargs="+", required=True, metavar="SRC_JSON")
    f.add_argument("--out", required=True)

    l = sub.add_parser("lint", help="structural problems in a locked table")
    l.add_argument("--locked", required=True)

    i = sub.add_parser("ids", help="give entries without one a stable id (c.<slug> / t.<slug>)")
    i.add_argument("--locked", required=True)
    i.add_argument("--apply", action="store_true", help="write (default: preview)")

    m = sub.add_parser("merge-newterms", help="fold newterms_*.txt into the table as keep_source terms")
    m.add_argument("--locked", required=True)
    m.add_argument("files", nargs="+")
    m.add_argument("--apply", action="store_true", help="write (default: preview)")
    m.add_argument("--category", default="new")

    a = ap.parse_args(argv)
    if a.cmd == "build":
        seed = glossary_seed.load_seed(a.config, a.analysis)
        write_locked(build_locked(seed), a.out)
        print(f"locked glossary -> {a.out}")
        dropped = glossary_clean.title_only(seed.get("characters", []))
        if dropped:
            sys.stderr.write(f"dropped {len(dropped)} character(s) whose whole name is a title word: "
                             f"{', '.join(dropped)}\n  (if one is a surname, add it to the glossary by hand)\n")
    elif a.cmd == "filter":
        out = filter_locked(load_locked(a.locked), _texts_from_files(a.sources))
        write_locked(out, a.out)
        k, t = out["_meta"]["kept"], out["_meta"]["total"]
        print(f"filtered glossary -> {a.out}: characters {k['characters']}/{t['characters']}, "
              f"terms {k['terms']}/{t['terms']}")
    elif a.cmd == "lint":
        issues = lint_locked(load_locked(a.locked))
        print(json.dumps(issues, ensure_ascii=False, indent=1))
        sys.stderr.write(f"{len(issues)} issue(s)\n")
        return 1 if issues else 0
    elif a.cmd == "ids":
        locked = load_locked(a.locked)
        n = assign_ids(locked)
        print(f"{n} id(s) to add")
        if a.apply and n:
            backup_file(a.locked)
            write_locked(locked, a.locked)
            print(f"written -> {a.locked}")
        elif n:
            print("(preview; add --apply to write)")
    elif a.cmd == "merge-newterms":
        locked = load_locked(a.locked)
        per_file = {}
        for p in a.files:
            with open(p, encoding="utf-8") as fh:
                per_file[p] = [x for x in (parse_newterm(l) for l in fh.read().splitlines()) if x]
        conflicts = newterm_conflicts(per_file, locked)
        for k, v in conflicts.items():
            print(f"CONFLICT {k}: " + "; ".join(f"{d} ({', '.join(os.path.basename(f) for f in fs)})"
                                               for d, fs in v.items()))
        pairs = [p for ps in per_file.values() for p in ps
                 if normalize_apostrophes(p[0]).lower() not in conflicts]
        added, skipped = merge_newterms(locked, pairs, a.category)
        print(f"new: {len(added)}  already known: {len(skipped)}  conflicts (not merged): {len(conflicts)}")
        for n in added:
            print(f"  + {n}")
        if a.apply:
            backup_file(a.locked)
            write_locked(locked, a.locked)
            print(f"written -> {a.locked}")
        elif added:
            print("(preview; add --apply to write)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

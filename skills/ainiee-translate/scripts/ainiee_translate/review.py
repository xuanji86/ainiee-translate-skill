"""Adversarial review pass — the deterministic half. Model-side roles (Reviewer /
Challenger / Consistency auditor) are subagents; this module is everything the
main agent runs between them so that no finding reaches cache.json un-gated:

  benchmark  current cache vs an older snapshot -> which segments a human changed
             (recall denominator; term-only edits excluded via config)
  inventory  term inventory for the Consistency auditor (English term -> segments,
             co-occurrence hints, verbatim repeated source sentences)
  blind      target-language-only copy of each group for the Blind Reader -> groups/blind_X.json
  hints      validate the Blind Reader's flags_X.jsonl -> hints_X.json (flagged segments + source)
             for the Reviewer; bad quotes and severity 1 -> rejected_flags_X.jsonl
  coverage   check the Pair Reader's read_X.jsonl: problems only, every quote verbatim, closed by an end
             row (a file without it was never finished) -> pairs_X.json (issues + both texts, for the
             Reviewer) + coverage.json; --todo: groups/read_X.json, the segments not yet read in their
             current wording
  artifacts  does every stage's output file of a group exist and is it complete? exit 1 names what is
             missing (an agent that reports "done" is not evidence)
  pre        mechanical gate on Reviewer findings -> findings_X.pre.jsonl / rejected_X.jsonl
             (also: duplicate ids rejected; `flags` kept only when they are this group's Blind Reader
             flags on the finding's own segment)
  check      read-only lint of a Reviewer's findings_X.jsonl (brief rules + this gate); exit 1 on errors
             (--verdicts: a Challenger's verdicts_X.jsonl against challenge_X.jsonl)
  bundle     (--strict: refuse, printing MISSING <role>…, when the previous stage left no complete output)
             one read-once md for a group's Reviewer (runs hints + coverage first) or Challenger
             (runs pre + segs --mode slim first): role prompt, taxonomy, rules, redlines, inputs
  segs       the findings a Challenger must judge -> challenge_X.jsonl + their segments -> segs_X.json;
             --mode slim: every A/B challenged, flagged C/D auto-accepted (verdicts_X.auto.jsonl);
             --tier (v1.13): Blind-flag-corroborated findings below --min-sev auto-accepted
  rules      per-group slice of glossary + rulings bullets -> rules_X.json (agents read this, not
             the whole EXAMPLES.md)
  stats      per-stage yield -> stats.md (is each stage / tier worth its tokens?)
  final      merge Challenger verdicts -> apply_X.json (A/B, ready for `polish write`)
             + review_X.md (C/D and human-only A) + rejected_X.jsonl (the gate's rejects plus this
             run's; a rerun replaces its own rows)
  merge      every group's leftover C/D into one review_ALL.md sorted by severity
  score      recall / precision against benchmark.json (benchmark groups only)
  log        append a provenance row (stage, model, agent, file[, tokens, segments]) to review_log.jsonl
  ledger     tokens per stage / model from the log (which stage is worth its tokens?)
  import     another reviewer's findings (Codex, a human) -> findings_X.jsonl, then the same gate
  dual-merge independent reviewers' issue lists -> one editor input, segments both flagged first
  --run R    keep a pass's files in <review>/<R>/ (config.json / EXAMPLES.md stay shared in the root)

Layout (default DIR = <cache dir>/review): groups/grp_X_src.json from
`batch split --stage review --prefix`, findings_X.jsonl from Reviewers,
verdicts_X.jsonl from Challengers, config.json with the project's rules:

  {"redline": [regex…],     # protected renderings: multiset in offending == proposed
                            # ("change forbidden, mention allowed"); an entry may be
                            # {"re": regex, "waivable": true}: a finding with "redline_waiver"
                            # may change it and is always challenged
   "settled": [regex…],     # settled renderings: may be added, never removed (a longer settled
                            # rendering containing it, 医生 -> 首席医生, counts as kept)
   "glossary_settled": true,# also treat every glossary `dst` as settled (default); an A finding may
                            # drop a glossary-only dst (always challenged)
   "forbid": "[「」\\"]",    # characters proposed text must not add (ones already in offending may stay)
   "soft_block": [...],     # audit soft kinds that must not newly appear
   "term_only": [[a, b]…],  # benchmark: edits that are only these swaps don't count
   "norm": [[regex, repl]…],# benchmark: extra symmetric normalisation
   "leak_files": [md…]}     # score: files whose table cells are known "answers"

Gate rules (per finding, in order): required fields and their types; category in A-D;
severity absent or the int 1/2/3; `offending` occurs exactly once in the reviewed text;
redline/settled/forbid (whole matches, counted);
`<i>/<b>` parity via audit.lint_pair; no new soft_block issue; Latin-token
multiset unchanged unless `latin_change` on an A finding (-> human review);
a sentence-scale rewrite (offending >= REWRITE_MIN Han chars) must keep its Han
length within REWRITE_RATIO of the original, so a rewrite cannot silently drop
or pad content.
"""
import argparse
import collections
import datetime
import hashlib
import json
import os
import re

from . import audit, cache_io, state, verify
from .helpers import character_names

LATIN = re.compile(r"[A-Za-z][A-Za-z’'\-]*")
HAN = re.compile(r"[一-鿿]")
NEVER = re.compile(r"(?!x)x")
DEFAULT_SOFT_BLOCK = ["cjk_corner_quote", "odd_ascii_quotes", "halfwidth_punct", "halfwidth_period", "ascii_ellipsis"]
DEFAULT_LEAK_FILES = ["DEFECT_TAXONOMY.md", "AI_FLAVOR_CHECKLIST.md", "EXAMPLES.md"]
CATEGORY_RE = re.compile(r"(?:降为|升为|改为|改|应为|应归|归为|归|reclassif\w* as|as)\s*([ABCD])(?![A-Za-z])")
SEVERITY_RE = re.compile(r"severity\D{0,8}([123])\D{0,6}(?:降为|改为|改|应为|->|→)\s*([123])")
REWRITE_MIN = 12              # Han chars in `offending` from which a finding counts as a sentence rewrite
REWRITE_RATIO = (0.5, 2.0)    # allowed Han(proposed)/Han(offending) for such rewrites


# ------------------------------------------------------------------ IO ----
def read_jsonl(p):
    with open(p, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def write_jsonl(p, rows):
    with open(p, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def append_jsonl(p, rows):
    with open(p, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def write_json(p, obj):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def group_of(path: str) -> str:
    # everything up to the suffix is the id, so "codex-1" / "ch11_b" are not cut at the "-" / "_"
    m = re.match(r"(?:findings|verdicts|flags)_(.+?)(?:\.pre|\.auto)?(?:\.jsonl?)?$", os.path.basename(path))
    if not m:
        raise ValueError(f"cannot infer group id from {path!r} (expected findings_X / flags_X .jsonl)")
    return m.group(1)


def _group_file(paths: "Paths", arg: str, pattern: str) -> str:
    """A bare group id ("cx-b1", like rules/final take) -> that group's file in this run; a path stays."""
    if os.sep in arg or arg.endswith((".jsonl", ".json")):
        return arg
    return paths.f(pattern.format(arg))


class Paths:
    """<cache dir>/review is the root (config.json, EXAMPLES.md, prompts — shared by every run);
    with `run`, a pass's files live in <root>/<run>/ so a second pass never collides with the first."""
    def __init__(self, cache: str, dir: str | None = None, run: str | None = None):
        self.cache = cache
        self.root = dir or os.path.join(os.path.dirname(os.path.abspath(cache)), "review")
        self.dir = os.path.join(self.root, run) if run else self.root
        self.groups = os.path.join(self.dir, "groups")

    def f(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def shared(self, name: str) -> str:
        """A run's own copy if it has one, else the root's."""
        p = self.f(name)
        return p if os.path.exists(p) else os.path.join(self.root, name)

    def group_src(self, g: str) -> dict[int, dict]:
        """The text the reviewer actually saw (a benchmark group = old text); falls back to the cache."""
        p = os.path.join(self.groups, f"grp_{g}_src.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return {int(r["text_index"]): r for r in json.load(f)}
        proj = cache_io.load_cache(self.cache)
        return {it.text_index: {"text_index": it.text_index, "source_text": it.source_text or "",
                                "translated_text": it.translated_text or ""}
                for it in cache_io.iter_items(proj) if (it.source_text or "").strip()}


# --------------------------------------------------------------- rules ----
def _hits(rx: re.Pattern, s: str) -> collections.Counter:
    """Whole matches, counted. (`findall` would return the capture groups of a pattern that has any.)"""
    return collections.Counter(m.group(0) for m in rx.finditer(s))


class Rules:
    def __init__(self, cfg: dict, glossary_dst: list[str] = (), protected: dict | None = None):
        # text a meaning fix removed (provenance): a proposal must not bring it back
        self.protected = protected or {}
        self.tag_exc: set[int] = set()     # decisions.json: segments whose <i>/<b> counts may differ
        red = [r if isinstance(r, str) else r["re"] for r in cfg.get("redline", [])]
        self.redline = re.compile("|".join(red)) if red else NEVER
        # redline entries given as {"re": …, "waivable": true} may be changed by a finding that
        # carries "redline_waiver": "<why>" (e.g. a rank the source contradicts); such a finding
        # is always sent to the Challenger and never auto-accepted.
        self.redline_hard = [re.compile(r if isinstance(r, str) else r["re"]) for r in cfg.get("redline", [])
                             if isinstance(r, str) or not r.get("waivable")]
        # longest first, so 翠鸟号舰长 is matched whole rather than as 翠鸟号 (see settled_removed)
        settled = sorted(set(cfg.get("settled", [])), key=len, reverse=True)
        gl = sorted({re.escape(t) for t in glossary_dst} if cfg.get("glossary_settled", True) else (),
                    key=len, reverse=True)
        self.settled = re.compile("|".join(settled)) if settled else NEVER
        # glossary `dst` are settled too, but a context-free dst (Doctor -> 医生) is sometimes the
        # mistranslation itself (chief medical officer -> 医生): an A finding may remove one (always challenged)
        self.settled_gl = re.compile("|".join(gl)) if gl else NEVER
        self.settled_all = re.compile("|".join(sorted(settled + gl, key=len, reverse=True))) if settled or gl else NEVER
        forbid = cfg.get("forbid", r"[「」\"]")
        self.forbid = re.compile(forbid) if forbid else NEVER
        self.soft_block = set(cfg.get("soft_block", DEFAULT_SOFT_BLOCK))
        self.term_only = [tuple(x) for x in cfg.get("term_only", [])]
        self.norm = [(re.compile(p), r) for p, r in cfg.get("norm", [])]
        self.leak_files = list(cfg.get("leak_files", DEFAULT_LEAK_FILES))

    def settled_removed(self, off: str, prop: str) -> set[str]:
        """Settled renderings in `off` that `prop` drops. Replacing one with a longer settled rendering
        that contains it (医生 -> 首席医生, 翠鸟号 -> 翠鸟号舰长) is not a removal -- but only a rendering
        `prop` newly introduces counts, so 翠鸟号舰长 already standing in `off` cannot cover a dropped 翠鸟号.
        Occurrences are counted: two 翠鸟号 in `off` and one in `prop` is a removal."""
        was, kept = _hits(self.settled_all, off), _hits(self.settled_all, prop)
        new = [t for t in kept if kept[t] > was[t]]
        return {t for t in was if kept[t] < was[t] and not any(t in k for k in new)}

    def violation(self, off: str, prop: str, waiver: bool = False, category: str = "") -> tuple[str, set[str]]:
        """-> (reason or '', glossary-only settled renderings an A finding is allowed to drop)."""
        if _hits(self.forbid, prop) - _hits(self.forbid, off):   # introduced, not merely kept from `off`
            return "forbid_char", set()
        if _hits(self.redline, off) != _hits(self.redline, prop):
            if not waiver or any(_hits(rx, off) != _hits(rx, prop) for rx in self.redline_hard):
                return "E_redline", set()
        gone = self.settled_removed(off, prop)
        if gone and not (category == "A" and all(self.settled_gl.fullmatch(t) and not self.settled.fullmatch(t)
                                                 for t in gone)):
            return "E_settled_removed", set()
        return "", gone

    def normalize(self, s: str) -> str:
        """Symmetric: apply to both old and new text; a diff that vanishes is term-only."""
        for a, b in self.term_only:
            s = s.replace(a, b)
        for rx, r in self.norm:
            s = rx.sub(r, s)
        s = re.sub(r"([一-鿿]) +(?=[一-鿿，。、；：？！“”『』（）—…])", r"\1", s)  # spaces left by de-Latinising
        return s


def load_rules(paths: Paths, locked: str | None = None) -> Rules:
    cfg = {}
    cp = paths.shared("config.json")
    if os.path.exists(cp):
        with open(cp, encoding="utf-8") as f:
            cfg = json.load(f)
    dst: list[str] = []
    locked = locked or cfg.get("glossary") or os.path.join(os.path.dirname(os.path.abspath(paths.cache)),
                                                             "glossary.locked.json")
    if cfg.get("glossary_settled", True) and locked and os.path.exists(locked):
        with open(locked, encoding="utf-8") as f:
            gl = json.load(f)
        # "飞艇/飞船": each alternative is a settled rendering (the whole string never occurs in text)
        dst = [d for t in gl.get("terms", []) if not t.get("keep_source")
               for d in verify.split_dst(t.get("dst") or "")]
    d = state.load(paths.cache)
    cfg = dict(cfg, settled=list(cfg.get("settled", [])) + [re.escape(x) for x in state.settled_dst(d)])
    r = Rules(cfg, dst, state.protected_removals(paths.cache))
    r.tag_exc = state.tag_exceptions(d)
    return r


# ---------------------------------------------------------------- gate ----
def _sev(x) -> int | None:
    if isinstance(x, str) and x.strip().isdigit():
        x = int(x)
    return x if isinstance(x, int) and not isinstance(x, bool) and x in (1, 2, 3) else None


def check(f: dict, seg: dict | None, rules: Rules) -> tuple[bool, str, str | None, list[str]]:
    """Gate one finding against the text it was written for. -> (ok, reason, new_text, settled_override);
    settled_override = glossary-only settled renderings an A finding drops (the caller must challenge it).
    Field types are checked here (bad_type / bad_severity) so later stages never meet a list where a
    string belongs; `pre` adds the cross-row rules (duplicate_id, flags on the finding's own segment)."""
    req = ("id", "text_index", "category", "offending", "proposed")
    if not isinstance(f, dict):
        return False, "bad_type", None, []
    if any(k not in f or f[k] in (None, "") for k in req):
        return False, "missing_field", None, []
    if (not isinstance(f["id"], (str, int)) or isinstance(f["id"], bool)
            or not all(isinstance(f[k], str) for k in ("offending", "proposed"))):
        return False, "bad_type", None, []
    if not isinstance(f["category"], str) or f["category"] not in ("A", "B", "C", "D"):
        return False, "bad_category", None, []
    if f.get("severity") is not None and _sev(f["severity"]) != f["severity"]:   # absent, or the int 1/2/3
        return False, "bad_severity", None, []
    if seg is None:
        return False, "unknown_index", None, []
    src, old = seg["source_text"], seg["translated_text"]
    off, prop = f["offending"], f["proposed"]
    n = old.count(off)
    if n != 1:
        return False, f"ambiguous({n})", None, []
    why, override = rules.violation(off, prop, waiver=bool(f.get("redline_waiver")), category=f["category"])
    if why:
        return False, why, None, []
    h_off, h_prop = len(HAN.findall(off)), len(HAN.findall(prop))
    if h_off >= REWRITE_MIN and not (REWRITE_RATIO[0] <= h_prop / h_off <= REWRITE_RATIO[1]):
        return False, f"rewrite_length({h_prop}/{h_off})", None, []
    new, why = cache_io.replace_once(old, off, prop)     # already_there / nested_title
    if why:
        return False, why, None, []
    hard, soft_new = audit.lint_pair(src, new, int(f["text_index"]) in rules.tag_exc)
    if hard:
        return False, "tag:" + ",".join(hard), None, []
    _, soft_old = audit.lint_pair(src, old)
    added = (set(soft_new) - set(soft_old)) & rules.soft_block
    if added:
        return False, "soft:" + ",".join(sorted(added)), None, []
    if collections.Counter(LATIN.findall(off)) != collections.Counter(LATIN.findall(prop)):
        if not (f.get("latin_change") and f["category"] == "A"):
            return False, "name_touch", None, []
    back = [x for x in rules.protected.get(int(f["text_index"]), ()) if x in new and x not in old]
    if back:
        return False, "E_reverts_fix", None, []
    return True, "", new, sorted(override)


def gate_detail(f: dict, seg: dict | None, rules: Rules, why: str) -> str:
    """What exactly tripped the gate, and the way out -- so an agent fixes the line instead of
    reading this module (ENT g5: a bundled Reviewer spent 6 of 12 turns finding out which settled
    term / protected fragment / Latin token a rejected finding touched)."""
    if seg is None or not isinstance(f.get("offending"), str) or not isinstance(f.get("proposed"), str):
        return ""
    off, prop, old = f["offending"], f["proposed"], seg["translated_text"]
    if why == "E_settled_removed":
        return f": drops settled {sorted(rules.settled_removed(off, prop))} -- keep it in proposed"
    if why == "E_redline":
        a, b = _hits(rules.redline, off), _hits(rules.redline, prop)
        return f": redline words {dict(a)} -> {dict(b)} -- keep them exactly"
    if why == "E_reverts_fix":
        new = old.replace(off, prop, 1)
        back = [x for x in rules.protected.get(int(f["text_index"]), ()) if x in new and x not in old]
        return (f": brings back {back}, text an earlier meaning fix removed -- word it differently"
                " (or leave it: the main agent can override)")
    if why == "name_touch":
        a, b = collections.Counter(LATIN.findall(off)), collections.Counter(LATIN.findall(prop))
        return (f": Latin tokens differ (removed {sorted((a - b).elements())}, added {sorted((b - a).elements())})"
                " -- only an A finding with \"latin_change\": true may change them (it goes to a human)")
    if why == "forbid_char":
        return f": proposed adds a forbidden character ({rules.forbid.pattern})"
    if why.startswith("ambiguous"):
        return ": offending must occur exactly once in ZH -- lengthen it" if old.count(off) else \
            ": offending is not in this segment's ZH -- copy it verbatim"
    return ""


def _seg(segs: dict[int, dict], ti) -> dict | None:
    """The segment a finding/flag points at; None for a missing or non-integer text_index."""
    return segs.get(int(ti)) if isinstance(ti, int) or (isinstance(ti, str) and ti.isdigit()) else None


def _flag_segs(paths: Paths, g: str) -> dict | None:
    """Blind Reader flags of group g: {flag id: text_index}; None when there is no flags file."""
    fp = paths.f(f"flags_{g}.jsonl")
    if not os.path.exists(fp):
        return None
    return {x.get("id"): str(x.get("text_index")) for x in read_jsonl(fp) if isinstance(x, dict)}


def _flag_ids(paths: Paths, g: str) -> set | None:
    fs = _flag_segs(paths, g)
    return None if fs is None else set(fs)


def _own_flags(f: dict, flag_segs: dict | None) -> list:
    """The finding's `flags` that are real Blind Reader flags on its own segment. `segs --tier/slim`
    lets a flagged finding skip the Challenger, so a flag that does not exist, or belongs to another
    segment, must not count."""
    fl = f.get("flags")
    if not isinstance(fl, list) or not flag_segs:
        return []
    return [x for x in fl if isinstance(x, (str, int)) and flag_segs.get(x) == str(f["text_index"])]


def check_file(paths: Paths, rules: Rules, g: str, path: str | None = None) -> list[str]:
    """Read-only lint of a Reviewer's findings_<g>.jsonl before `pre`: the Reviewer brief's own rules
    (fields, A/B/C only, no C severity 1, source_evidence on A/C, known flag ids, unique ids) plus the
    full gate (`check`). The Reviewer writes JSONL directly and runs this until it prints OK -- no
    builder script. Writes nothing. -> error lines (empty = OK)."""
    path = path or paths.f(f"findings_{g}.jsonl")
    segs = paths.group_src(g)
    flag_segs = _flag_segs(paths, g)
    errs, seen, cat, sev = [], set(), collections.Counter(), collections.Counter()
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    for ln, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            f = json.loads(line)
        except ValueError as e:
            errs.append(f"L{ln}: bad JSON ({e})")
            continue
        if not isinstance(f, dict):
            errs.append(f"L{ln}: not a JSON object")
            continue
        i = f.get("id") or f"L{ln}"
        miss = [k for k in ("id", "text_index", "category", "severity", "offending", "proposed", "reason")
                if f.get(k) in (None, "")]
        if miss:
            errs.append(f"{i}: missing {miss}")
            continue
        if i in seen:
            errs.append(f"{i}: duplicate id")
        seen.add(i)
        c, s = f["category"], f["severity"]
        if s not in (1, 2, 3):
            errs.append(f"{i}: severity must be 1/2/3")
        if c == "D" and g != "D":
            errs.append(f"{i}: no D findings (cross-segment consistency is the Consistency auditor's)")
        elif c == "C" and s == 1:
            errs.append(f"{i}: drop C severity 1 (not adopted by default)")
        if c in ("A", "C") and not f.get("source_evidence"):
            errs.append(f"{i}: source_evidence required for {c}")
        fl = f.get("flags") or []
        if not isinstance(fl, list) or not all(isinstance(x, (str, int)) for x in fl):
            errs.append(f"{i}: flags must be a list of flag ids")
        elif flag_segs is not None:
            if set(fl) - set(flag_segs):
                errs.append(f"{i}: unknown flags {sorted(set(fl) - set(flag_segs))}")
            other = [x for x in fl if x in flag_segs and x not in _own_flags(f, flag_segs)]
            if other:
                errs.append(f"{i}: flags of another segment {other}")
        ok, why, _, _ = check(f, _seg(segs, f["text_index"]), rules)
        if not ok:
            errs.append(f"{i}: gate {why}{gate_detail(f, _seg(segs, f['text_index']), rules, why)}")
        cat[c] += 1
        sev[s] += 1
    print("\n".join(errs) if errs else "OK")
    print(f"[{g}] findings={len(seen)} cat={dict(sorted(cat.items(), key=str))} sev={dict(sorted(sev.items(), key=str))} errors={len(errs)}")
    return errs


def pre(paths: Paths, rules: Rules, files: list[str]) -> list[dict]:
    out = []
    for p in files:
        g = group_of(p)
        segs = paths.group_src(g)
        flag_segs = _flag_segs(paths, g)
        ok_rows, bad_rows, stats, seen = [], [], collections.Counter(), set()
        for f in read_jsonl(p):
            raw, f = f, (f if isinstance(f, dict) else {"_raw": f})
            ok, why, new, override = check(raw, _seg(segs, f.get("text_index")), rules)
            if ok and f["id"] in seen:   # `final` keys findings by id: a second one would silently replace the first
                ok, why = False, "duplicate_id"
            if ok:
                seen.add(f["id"])
                f["_new_text"] = new
                if f.get("flags"):
                    own = _own_flags(f, flag_segs)
                    if own != f["flags"]:
                        f["_flags_dropped"], f["flags"] = f["flags"], own
                        stats["flags_dropped"] += 1
                if override:   # an A finding dropping a glossary-only dst: let it through, never unchallenged
                    f["_settled_override"] = override
                if f.get("redline_waiver") or override:
                    f["_force_challenge"] = True
                if f.get("latin_change") and f["category"] == "A":
                    f["_human"] = True
                ok_rows.append(f)
                stats[f["category"]] += 1
            else:
                f["_reject"] = why
                bad_rows.append(f)
                stats["rej:" + why.split("(")[0].split(":")[0]] += 1
        write_jsonl(paths.f(f"findings_{g}.pre.jsonl"), ok_rows)
        write_jsonl(paths.f(f"rejected_{g}.jsonl"), bad_rows)
        row = {"group": g, "in": len(ok_rows) + len(bad_rows), "ok": len(ok_rows), "rejected": len(bad_rows),
               "stats": dict(stats)}
        out.append(row)
        print(f"[{g}] in={row['in']} ok={row['ok']} rejected={row['rejected']}  {row['stats']}")
    return out


MODES = ("all", "tier", "slim")


def needs_challenge(f: dict, min_sev: int = 3, sample: float = 0.0, mode: str = "tier") -> str:
    """Assignment rule -> why this finding goes to the Challenger ('' = auto-accept).

    mode "tier" (v1.13): a trilogy run (7357 gated findings): of 5034 findings backed by a Blind Reader
    flag the Challenger rejected 5 (0.1%); of 2323 without one 152 (6.5%). So flagged findings below
    `min_sev` are auto-accepted. But the Challenger was then forbidden to veto a flagged finding as
    "the original was fine", so that 0.1% partly measures the rule, not the findings.

    mode "slim" (v1.16, pilot-book run): every A/B is challenged, because a passed A/B is written into
    the book with nobody looking again -- of 42 flagged A/B challenged in g1-g2, 12 came back amended
    (the proposed fix itself was wrong) and would have gone in as-is under "tier". Every C/D is
    challenged too (v1.23): a flagged C used to be auto-accepted because "it lands on the human list
    anyway", but in full-auto runs nobody reads that list -- Kobayashi Maru took 703 flagged C rewrites
    into the book unchecked, and an independent Codex pass then disagreed with keeping 318 of them."""
    if f.get("_force_challenge") or f.get("redline_waiver"):
        return "waiver"
    if f.get("latin_change"):
        return "latin"
    if mode == "all":
        return "all"
    if mode == "slim":
        return "ab" if f.get("category") in ("A", "B") else "c"
    if not f.get("flags"):
        return "unflagged"
    if int(f.get("severity") or 0) >= min_sev:
        return "severity"
    if sample and int(hashlib.md5(str(f["id"]).encode()).hexdigest(), 16) % 10000 < sample * 10000:
        return "sample"
    return ""


def segs_for(paths: Paths, files: list[str], tier: bool = False, min_sev: int = 3, sample: float = 0.0,
             mode: str | None = None) -> None:
    """-> challenge_X.jsonl (findings the Challenger must judge) + segs_X.json (their segments).
    mode "all" (default): everything is challenged. "tier" (--tier): flag-corroborated findings below
    `min_sev` are accepted without a Challenger (verdicts_X.auto.jsonl), except a deterministic `sample`
    fraction kept as a spot check. "slim": A/B/C/D all challenged (v1.23). See needs_challenge."""
    mode = mode or ("tier" if tier else "all")
    note = {"tier": "auto: corroborated by Blind Reader flag",
            }.get(mode, "")
    for p in files:
        g = group_of(p)
        segs = paths.group_src(g)
        fs = read_jsonl(p)
        why = {f["id"]: needs_challenge(f, min_sev, sample, mode) for f in fs}
        chal = [f for f in fs if why[f["id"]]]
        auto = [{"id": f["id"], "verdict": "accept", "reason": note} for f in fs if not why[f["id"]]]
        write_jsonl(paths.f(f"challenge_{g}.jsonl"), [{k: v for k, v in f.items() if k != "_new_text"} for f in chal])
        ap = paths.f(f"verdicts_{g}.auto.jsonl")
        if auto:
            write_jsonl(ap, auto)
        elif os.path.exists(ap):
            os.remove(ap)
        idx = sorted({int(f["text_index"]) for f in chal})
        rows = [{"text_index": i, "source_text": segs[i]["source_text"], "translated_text": segs[i]["translated_text"]}
                for i in idx if i in segs]
        op = paths.f(f"segs_{g}.json")
        write_json(op, rows)
        mix = collections.Counter(why[f["id"]] for f in chal)
        print(f"[{g}] challenge={len(chal)} auto={len(auto)} segs={len(rows)} {dict(mix)} -> {op}"
              + ("" if chal else "  (nothing to challenge: no Challenger needed for this group)"))


def blind(paths: Paths, groups: list[str]) -> None:
    """Strip the source: the Blind Reader must judge the target text the way a reader of the book does."""
    for g in groups:
        segs = paths.group_src(g)
        rows = [{"text_index": i, "translated_text": r["translated_text"]} for i, r in sorted(segs.items())]
        ctx_p = os.path.join(paths.groups, f"grp_{g}_ctx.json")
        ctx = []
        if os.path.exists(ctx_p):
            with open(ctx_p, encoding="utf-8") as f:
                ctx = [{"text_index": r["text_index"], "translated_text": r.get("translated_text") or ""}
                       for r in json.load(f)]
        op = os.path.join(paths.groups, f"blind_{g}.json")
        write_json(op, {"context": ctx, "segments": rows})
        print(f"[{g}] blind segments={len(rows)} context={len(ctx)} -> {op}")


def hints(paths: Paths, files: list[str]) -> list[dict]:
    """flags_X.jsonl rows {id, text_index, quote, why[, severity]} -> hints_X.json grouped per segment,
    with the source attached, for the Reviewer. A flag whose quote is not in the segment is rejected, and
    so is severity 1 ("could go either way"): of 618 such flags in Homecoming, 20 led to a change."""
    out = []
    for p in files:
        g = group_of(p)
        segs = paths.group_src(g)
        per, bad = collections.defaultdict(list), []
        for fl in read_jsonl(p):
            ti = fl.get("text_index")
            seg = _seg(segs, ti)
            q = (fl.get("quote") or "").strip()
            if seg is None:
                fl["_reject"] = "unknown_index"
            elif not q or q not in seg["translated_text"]:
                fl["_reject"] = "quote_not_found"
            elif str(fl.get("severity")) == "1":
                fl["_reject"] = "severity_1"
            else:
                per[int(ti)].append({k: fl.get(k) for k in ("id", "quote", "why", "severity") if fl.get(k) is not None})
                continue
            bad.append(fl)
        rows = [{"text_index": i, "source_text": segs[i]["source_text"], "translated_text": segs[i]["translated_text"],
                 "flags": fl} for i, fl in sorted(per.items())]
        write_json(paths.f(f"hints_{g}.json"), rows)
        write_jsonl(paths.f(f"rejected_flags_{g}.jsonl"), bad)
        row = {"group": g, "flags": sum(len(v) for v in per.values()), "segments": len(rows), "rejected": len(bad)}
        out.append(row)
        print(f"[{g}] flags={row['flags']} on {row['segments']} segs, rejected={row['rejected']} -> hints_{g}.json")
    return out


def _fp(seg: dict) -> str:
    return hashlib.sha1((seg["source_text"] + "\0" + seg["translated_text"]).encode("utf-8")).hexdigest()[:16]


def _read_ok(paths: Paths) -> dict:
    """<review root>/read_ok.json: {text_index: fingerprint of the source+translation a finished pair read
    raised nothing on}. It saves re-reading, it does not certify the segment: one reader misses most
    errors (known-error test: 7 of 46). Shared by every --run, so a later pass only re-reads segments whose text changed since."""
    p = os.path.join(paths.root, "read_ok.json")
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def read_todo(paths: Paths, groups: list[str]) -> None:
    """groups/read_X.json: the segments of group X the Pair Reader still has to read (all of them on a
    first pass; afterwards only those not yet read, or with an issue, in their current wording)."""
    known = _read_ok(paths)
    for g in groups:
        segs = paths.group_src(g)
        rows = [{k: segs[i][k] for k in ("text_index", "source_text", "translated_text")}
                for i in sorted(segs) if known.get(str(i)) != _fp(segs[i])]
        op = os.path.join(paths.groups, f"read_{g}.json")
        write_json(op, rows)
        print(f"[{g}] to read={len(rows)} carried={len(segs) - len(rows)} -> {op}")


READ_KINDS = {"omission": ("source_quote",), "addition": ("quote",), "mistranslation": ("source_quote", "quote")}


def coverage(paths: Paths, groups: list[str]) -> int:
    """Locked wrapper: parallel Reviewer bundles run coverage for their own groups at once, and all of
    them read-modify-write the shared coverage.json / read_ok.json."""
    with cache_io.locked(os.path.join(paths.root, "coverage.json")):
        return _coverage(paths, groups)


def _todo_last(paths: Paths, g: str) -> int | None:
    """The last segment the Pair Reader of group g was given (None: its to-read list was empty)."""
    todo = _load(os.path.join(paths.groups, f"read_{g}.json"))
    idx = [int(r["text_index"]) for r in todo] if todo is not None else list(paths.group_src(g))
    return max(idx, default=None)


def read_ledger(path: str, last: int | None) -> tuple[list[tuple[int, dict]], str]:
    """A reader's output: problem rows only, closed by {"end": <last text_index given>, "issues": <row count>}.
    -> ([(line number, row)], why it is not a finished file, "" when it is). There is no row per clean
    segment: readers stamped those by script, so they proved nothing (Homecoming)."""
    if last is None:
        return [], ""
    if not os.path.exists(path):
        return [], "no file"
    rows, end = [], None
    with open(path, encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError as e:
                return rows, f"L{ln}: bad JSON ({e})"
            if isinstance(r, dict) and "end" in r:
                end = r
            else:
                rows.append((ln, r))
    if end is None:
        return rows, 'no end row {"end": ' + str(last) + ', "issues": N}: the read was not finished'
    if str(end["end"]) != str(last):
        return rows, f"end row says {end['end']}, the last segment is {last}"
    if str(end.get("issues")) != str(len(rows)):
        return rows, f"end row counts {end.get('issues')} issue(s), the file has {len(rows)}"
    return rows, ""


def _coverage(paths: Paths, groups: list[str]) -> int:
    """Check each Pair Reader's read_X.jsonl (format: read_ledger). A problem row is
    {"text_index", "kind": omission|addition|mistranslation, "note",
     "source_quote" (verbatim in the source; omission, mistranslation),
     "quote" (verbatim in the translation; addition, mistranslation)}.
    Valid issues go to pairs_X.json for the Reviewer; coverage.json keeps the per-group tally, including
    issue segments that findings_X.jsonl (once written) does not touch. Only a finished file marks its
    segments as read (read_ok.json, so a later pass skips them). -> number of errors."""
    cp = paths.f("coverage.json")
    report = _load(cp, {})
    total, done = 0, False
    known = _read_ok(paths)
    for g in groups:
        segs = paths.group_src(g)
        rp = paths.f(f"read_{g}.jsonl")
        rows, unfinished = read_ledger(rp, _todo_last(paths, g))
        if unfinished == "no file":                     # nothing was read: report it, write nothing
            print(f"no ledger: {rp}\n[{g}] segments={len(segs)} errors=1")
            total += 1
            continue
        errs, per = [unfinished] if unfinished else [], collections.defaultdict(list)
        for ln, r in rows:
            seg = _seg(segs, r.get("text_index")) if isinstance(r, dict) else None
            if seg is None:
                errs.append(f"L{ln}: unknown text_index")
                continue
            ti, need = int(r["text_index"]), READ_KINDS.get(r.get("kind"))
            if need is None:
                errs.append(f"L{ln} [{ti}]: kind must be {'/'.join(READ_KINDS)} (problems only, no ok rows)")
                continue
            texts = {"source_quote": seg["source_text"], "quote": seg["translated_text"]}
            bad = [k for k in need if not isinstance(r.get(k), str) or not r[k].strip() or r[k] not in texts[k]]
            if bad or not r.get("note"):
                errs.append(f"L{ln} [{ti}]: {r['kind']} needs a note and verbatim {', '.join(bad) or 'quotes'}")
                continue
            per[ti].append({k: r[k] for k in ("kind", "source_quote", "quote", "note") if r.get(k)})
        if not errs:
            known.update({str(i): _fp(segs[i]) for i in segs if i not in per})
        for i in per:
            known.pop(str(i), None)
        write_json(paths.f(f"pairs_{g}.json"),
                   [{"text_index": i, "source_text": segs[i]["source_text"],
                     "translated_text": segs[i]["translated_text"], "issues": per[i]} for i in sorted(per)])
        fp = paths.f(f"findings_{g}.jsonl")
        touched = {str(f.get("text_index")) for f in read_jsonl(fp) if isinstance(f, dict)} if os.path.exists(fp) else None
        row = {"segments": len(segs), "finished": not unfinished, "issue_segments": len(per),
               "issues": sum(len(v) for v in per.values()), "errors": len(errs)}
        if touched is not None:
            row["unanswered"] = [i for i in sorted(per) if str(i) not in touched]
        report[g] = row
        done = True
        total += len(errs)
        print("\n".join(errs) if errs else "OK")
        print(f"[{g}] segments={row['segments']} issue_segments={row['issue_segments']} issues={row['issues']} errors={len(errs)}"
              + (f" unanswered={row['unanswered']}" if row.get("unanswered") else "") + f" -> pairs_{g}.json")
    if done:
        write_json(cp, report)
        write_json(os.path.join(paths.root, "read_ok.json"), known)
    return total


def _missing_reads(paths: Paths, g: str) -> list[str]:
    """Which of group g's two readers left no complete output: "blind" / "pair"."""
    out = [] if os.path.exists(paths.f(f"flags_{g}.jsonl")) else ["blind"]
    return out + (["pair"] if read_ledger(paths.f(f"read_{g}.jsonl"), _todo_last(paths, g))[1] else [])


def artifacts(paths: Paths, groups: list[str]) -> dict[str, list[str]]:
    """{group: roles whose output is absent or incomplete}, from the files alone. Group D (the Consistency
    auditor) only owes findings_D.jsonl. An empty flags/findings file counts: the role found nothing."""
    out = {}
    for g in groups:
        miss = [] if g == "D" else _missing_reads(paths, g)
        if not os.path.exists(paths.f(f"findings_{g}.jsonl")):
            miss.append("consistency" if g == "D" else "reviewer")
        elif g != "D":
            ch = _load(paths.f(f"challenge_{g}.jsonl"))       # None: the Challenger's bundle never ran
            got = {v.get("id") for v in _load(paths.f(f"verdicts_{g}.jsonl"), []) if isinstance(v, dict)}
            if ch is None or {f["id"] for f in ch} - got:
                miss.append("challenger")
        out[g] = miss
        print(f"[{g}] " + ("OK" if not miss else "MISSING " + " ".join(miss)))
    return out


def load_verdicts(paths: Paths, g: str, findings) -> tuple[dict, bool]:
    """Group g's verdicts: auto-accepts (verdicts_g.auto.jsonl) overridden by the Challenger's.
    -> (verdicts by id, challenged). challenged=False: no Challenger was ever set up for g (no verdicts,
    auto or challenge file -- e.g. the consistency auditor's D group): every finding is accepted for the
    human list only and the caller must not auto-apply any. Otherwise a finding without a verdict is
    rejected as no_verdict (see resolve)."""
    dp = paths.f(f"verdicts_{g}.dual.jsonl")
    if os.path.exists(dp):   # Opus + Codex agreed (dual.finish): this replaces every other verdict
        return {v["id"]: v for v in read_jsonl(dp)}, True
    if os.path.exists(sp := paths.f(f"dual/state_{g}.json")):   # never fall back to one side's verdicts
        raise SystemExit(f"[{g}] {sp} exists but {os.path.basename(dp)} does not: the dual negotiation is not "
                         "finished. Negotiate the open items, then run `dual finish` (--force tie-breaks what is "
                         "still open); to judge this group without Codex, delete the state file")
    vp, autop, cp = (paths.f(f"verdicts_{g}.jsonl"), paths.f(f"verdicts_{g}.auto.jsonl"),
                     paths.f(f"challenge_{g}.jsonl"))
    if not any(os.path.exists(p) for p in (vp, autop, cp)):
        return {fid: {"verdict": "accept", "reason": "no challenger"} for fid in findings}, False
    verdicts = {v["id"]: v for v in read_jsonl(autop)} if os.path.exists(autop) else {}
    if os.path.exists(vp):
        verdicts.update({v["id"]: v for v in read_jsonl(vp)})   # a real verdict overrides an auto one
    return verdicts, True


def resolve(f: dict, v: dict | None, segs: dict, rules: Rules) -> str:
    """Apply Challenger verdict `v` to finding `f` in place -> '' if it survives, else its reject reason.
    The single place that turns a verdict into the final proposed / category / severity: `final`,
    `leftover` (merge) and `pick` all call it, so they can never disagree on what survived.

    - verdict must be accept / reject / amend (case and outer blanks ignored); anything else, or an
      amend without a non-empty `amended`, is rejected as bad_verdict:<value>.
    - amend: `amended` replaces `proposed` and goes through the gate again (`check`) on `segs`.
    - explicit `category` / `severity` fields reclassify; a malformed one rejects the finding.
      Without them CATEGORY_RE / SEVERITY_RE on the free-text reason are a fallback, but the regex may
      never move a C/D finding into A/B (auto write-back): free text like "不应改为 A，维持 C" matches it."""
    if not v:
        return "challenger:no_verdict"
    raw = v.get("verdict")
    verdict = raw.strip().lower() if isinstance(raw, str) else raw
    if verdict not in ("accept", "reject", "amend"):
        return f"bad_verdict:{raw}"
    reason = v.get("reason", "") or ""
    if verdict == "reject":
        return "challenger:" + reason
    if verdict == "amend":
        amended = v.get("amended")
        if not isinstance(amended, str) or not amended.strip():
            return f"bad_verdict:{raw}"
        f["proposed"] = amended
        ok, why, _, _ = check(f, _seg(segs, f["text_index"]), rules)
        if not ok:
            return "amend_failed:" + why
    cat, sev = v.get("category"), v.get("severity")
    if cat not in (None, ""):
        if not isinstance(cat, str) or cat.strip().upper() not in ("A", "B", "C", "D"):
            return f"bad_verdict:category={cat}"
        f["category"] = cat.strip().upper()
    elif m := CATEGORY_RE.search(reason):
        if not (m.group(1) in ("A", "B") and f["category"] not in ("A", "B")):
            f["category"] = m.group(1)
    if sev not in (None, ""):
        if _sev(sev) is None:
            return f"bad_verdict:severity={sev}"
        f["severity"] = _sev(sev)
    elif m := SEVERITY_RE.search(reason):
        f["severity"] = int(m.group(2))
    f["_verdict_reason"] = reason
    if v.get("dual"):
        f["_dual"] = True   # both model families agreed: applied like an A/B whatever its category
    return ""


def _apply_verdicts(findings: dict, verdicts: dict, segs: dict, rules: Rules):
    """-> (per_seg findings that survived, rejected)."""
    per_seg, rej = collections.defaultdict(list), []
    for fid, f in findings.items():
        why = resolve(f, verdicts.get(fid), segs, rules)
        if why:
            f["_reject"] = why
            rej.append(f)
            continue
        per_seg[int(f["text_index"])].append(f)
    return per_seg, rej


#: reject reasons only `final` writes (resolve + the apply step); everything else in rejected_X.jsonl is the gate's
FINAL_REJECTS = ("challenger:", "bad_verdict:", "amend_failed:", "apply_conflict", "combined_tag")


def final(paths: Paths, rules: Rules, groups: list[str]) -> list[dict]:
    out = []
    for g in groups:
        fp, vp = paths.f(f"findings_{g}.pre.jsonl"), paths.f(f"verdicts_{g}.jsonl")
        if not os.path.exists(fp):
            print(f"[{g}] no {os.path.basename(fp)}, skip (run `pre` first)")
            continue
        findings = {f["id"]: f for f in read_jsonl(fp)}
        verdicts, challenged = load_verdicts(paths, g, findings)
        if not challenged:   # a group without a Challenger (e.g. the consistency auditor): human list only
            for f in findings.values():
                f["_human"] = True
        elif not os.path.exists(vp) and not (os.path.exists(cp := paths.f(f"challenge_{g}.jsonl"))
                                             and not read_jsonl(cp)):
            print(f"[{g}] WARNING: no {os.path.basename(vp)}; challenged findings count as no_verdict")
        segs = paths.group_src(g)
        per_seg, rej = _apply_verdicts(findings, verdicts, segs, rules)
        apply_rows, review_rows = [], []
        for idx, fs in per_seg.items():
            seg = segs[idx]
            text = seg["translated_text"]
            auto = [f for f in fs if (f["category"] in ("A", "B") or f.get("_dual")) and not f.get("_human")]
            manual = [f for f in fs if f not in auto]
            kept = []
            for f in auto:   # several findings on one segment: apply in sequence on the same text
                text, why = cache_io.replace_once(text, f["offending"], f["proposed"])
                if why in ("", "already_there"):
                    kept.append(f)
                else:
                    f["_reject"] = f"apply_conflict:{why}"
                    rej.append(f)
                    print(f"[{g}] {f['id']} not applied, #{idx} changed under it: {why} {f['offending']!r}")
            if kept:
                hard, _ = audit.lint_pair(seg["source_text"], text, idx in rules.tag_exc)
                if hard:
                    for f in kept:
                        f["_reject"] = "combined_tag"
                        rej.append(f)
                else:
                    apply_rows.append({"text_index": idx, "polished_text": text, "_findings": [f["id"] for f in kept],
                                       "_patches": [[f["offending"], f["proposed"]] for f in kept]})
            review_rows.extend(manual)
        apply_rows.sort(key=lambda r: r["text_index"])
        review_rows.sort(key=lambda r: (-int(r.get("severity") or 0), int(r["text_index"])))
        write_json(paths.f(f"apply_{g}.json"), [{k: v for k, v in r.items() if not k.startswith("_")} for r in apply_rows])
        write_json(paths.f(f"apply_{g}.meta.json"), apply_rows)
        _write_review_md(paths.f(f"review_{g}.md"), review_rows, f"待过目（{g}）—— C/D 类与需人工的 A 类")
        # rejected_g.jsonl = the gate's rejects (from `pre`) + this run's; a rerun replaces the rows an
        # earlier `final` appended (told apart by their reason) instead of piling them up
        rp = paths.f(f"rejected_{g}.jsonl")
        gate = [r for r in (read_jsonl(rp) if os.path.exists(rp) else [])
                if not str(r.get("_reject", "")).startswith(FINAL_REJECTS)]
        write_jsonl(rp, gate + rej)
        row = {"group": g, "apply_segments": len(apply_rows), "review": len(review_rows), "rejected": len(rej)}
        out.append(row)
        print(f"[{g}] apply(A/B)={row['apply_segments']} segs  review(C/D/human)={row['review']}  rejected={row['rejected']}")
    return out


# --------------------------------------------------------- per-group rules ----
EX_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "have", "they", "them", "their", "then",
           "than", "what", "when", "were", "will", "your", "said", "just", "like", "been", "only", "over", "some",
           "HUD", "yes", "not", "but", "all", "one", "out", "his", "her", "him", "she"}


def rules_slice(paths: Paths, groups: list[str], locked: str | None, examples: list[str]) -> list[dict]:
    """-> rules_X.json per group: the glossary entries and EXAMPLES/rulings bullets that concern this
    group's source, so agents read a few KB instead of the whole (ever-growing) rulings file.
    A bullet with no Latin word is a general rule and is always kept; one with Latin words is kept
    when any of them (len >= 3, not a stopword) occurs in the group's source."""
    from .glossary import filter_locked
    from .helpers import normalize_apostrophes
    gl = {}
    if locked and os.path.exists(locked):
        with open(locked, encoding="utf-8") as f:
            gl = json.load(f)
    bullets = []
    for ex in examples:
        if not os.path.exists(ex):
            print(f"WARNING: {ex} not found"); continue
        cur = None
        for line in open(ex, encoding="utf-8"):
            if re.match(r"\s*(?:[-*]|\d+\.|\|)\s", line):
                cur = [line.rstrip("\n")]; bullets.append(cur)
            elif cur is not None and line.strip() and line.startswith((" ", "\t")):
                cur.append(line.rstrip("\n"))
            else:
                cur = None
    bullets = ["\n".join(b) for b in bullets]
    words = [{w.lower() for w in re.findall(r"[A-Za-z][A-Za-z’'\-]{2,}", normalize_apostrophes(b))
              if w.lower() not in {x.lower() for x in EX_STOP}} for b in bullets]
    full = sum(len(b) for b in bullets)
    out = []
    for g in groups:
        src = [r["source_text"] for r in paths.group_src(g).values()]
        corpus = normalize_apostrophes("\n".join(src)).lower()
        general = [b for b, w in zip(bullets, words) if not w]
        hit = [b for b, w in zip(bullets, words)
               if w and any(re.search(rf"(?<![a-z]){re.escape(x)}(?![a-z])", corpus) for x in w)]
        sub = filter_locked(gl, src) if gl else {}
        idx = sorted(paths.group_src(g))
        obj = {"group": g, "glossary": sub.get("terms", []), "characters": sub.get("characters", []),
               "general": general, "rulings": hit,
               "decisions": state.card(paths.cache, idx[0], idx[-1]) if idx else ""}
        op = paths.f(f"rules_{g}.json")
        write_json(op, obj)
        size = sum(len(b) for b in general + hit)
        row = {"group": g, "glossary": len(obj["glossary"]), "rulings": len(hit), "general": len(general),
               "chars": size, "of": full}
        out.append(row)
        print(f"[{g}] glossary={row['glossary']} rulings={row['rulings']} general={row['general']} "
              f"({size}/{full} chars of bullets) -> {op}")
    return out


# -------------------------------------------------------------- bundle ----
ROLES = ("reviewer", "challenger")


def _reference(name: str) -> str | None:
    """A file of the skill's references/ (plugin layout: scripts/ainiee_translate -> ../../references;
    source checkout: src/ainiee_translate -> ../../skills/ainiee-translate/references)."""
    here = os.path.dirname(os.path.abspath(__file__))
    up = os.path.dirname(os.path.dirname(here))
    for d in (os.path.join(up, "references"), os.path.join(up, "skills", "ainiee-translate", "references")):
        if os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return None


def _cmd(paths: Paths, *args: str) -> str:
    """A shell command running this package's review CLI on the same review dir (paths quoted)."""
    import shlex
    import sys
    scripts = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    run = ["--run", os.path.basename(paths.dir)] if paths.dir != paths.root else []
    parts = [sys.executable, "-m", "ainiee_translate.review", *args, "--dir", paths.root, *run]
    return f"PYTHONPATH={shlex.quote(scripts)} " + " ".join(shlex.quote(x) for x in parts)


PART_TOKENS = 18000   # per bundle file; the Read tool refuses files over ~25k tokens


def _tokens(s: str) -> int:
    """Rough token estimate (CJK ~1.2 per char, the rest ~3.5 chars per token): sizes the bundle parts."""
    han = len(re.findall(r"[\u3000-\u9fff\uff00-\uffef]", s))
    return int(han * 1.2 + (len(s) - han) / 3.5)


def _load(p, default=None):
    if not os.path.exists(p):
        return default
    if p.endswith(".jsonl"):
        return read_jsonl(p)
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def bundle(paths: Paths, g: str, role: str, prompt: str | None = None, mode: str = "slim",
           strict: bool = False) -> dict:
    """Everything one Reviewer / Challenger needs in one file, so it reads once and writes once
    (ENT pilot: Reviewers took 14.8 turns, Challengers 12, mostly Bash-python reads of a dozen files,
    each turn re-reading 56-100k of context). The mechanical steps that used to be separate Haiku
    agents run here first, on this group's own files only (never cache.json):
      reviewer:   hints (flags_g.jsonl -> hints_g.json) + coverage g (read_g.jsonl -> pairs_g.json),
                  and rules g when rules_g.json is missing
      challenger: pre (findings_g.jsonl -> findings_g.pre.jsonl) + segs --mode slim
    -> {"bundle": [paths], "warnings": [...], "chars": n, "tokens": [per part]}; bundle None = nothing to
    challenge. `strict`: {"missing": [roles]} instead of a bundle when the stage before left no complete
    output, so the caller re-runs that role rather than reviewing without it. Large groups are cut into parts of <= PART_TOKENS at segment boundaries (bundle_<role>_<g>.K.md)."""
    import contextlib
    import io
    warn: list[str] = []
    quiet = io.StringIO()
    rules = load_rules(paths)
    os.makedirs(paths.groups, exist_ok=True)
    if strict:
        miss = _missing_reads(paths, g) if role == "reviewer" else \
            ([] if os.path.exists(paths.f(f"findings_{g}.jsonl")) else ["reviewer"])
        if miss:
            return {"bundle": None, "missing": miss, "warnings": [], "chars": 0}
    if role == "reviewer":
        if not os.path.exists(paths.f(f"rules_{g}.json")):
            with contextlib.redirect_stdout(quiet):
                rules_slice(paths, [g], os.path.join(os.path.dirname(os.path.abspath(paths.cache)),
                                                    "glossary.locked.json"), [paths.shared("EXAMPLES.md")])
        fp = paths.f(f"flags_{g}.jsonl")
        if os.path.exists(fp):
            with contextlib.redirect_stdout(quiet):
                hints(paths, [fp])
        else:
            warn.append(f"no Blind Reader flags ({os.path.basename(fp)})")
        if os.path.exists(paths.f(f"read_{g}.jsonl")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                n = coverage(paths, [g])
            if n:
                warn.append("pair-read ledger has errors (main agent re-runs the Pair Reader): "
                            + " | ".join(buf.getvalue().strip().splitlines()[:5]))
        else:
            warn.append(f"no Pair Reader ledger (read_{g}.jsonl)")
    else:
        fp = paths.f(f"findings_{g}.jsonl")
        if not os.path.exists(fp):
            raise SystemExit(f"no {fp}: the Reviewer has not written its findings")
        with contextlib.redirect_stdout(quiet):
            pre(paths, rules, [fp])
            segs_for(paths, [paths.f(f"findings_{g}.pre.jsonl")], mode=mode)
        if not read_jsonl(paths.f(f"challenge_{g}.jsonl")):
            return {"bundle": None, "warnings": warn, "chars": 0}

    prompt = prompt or os.path.join(paths.root, "prompts", f"{role}.md")
    if not os.path.exists(prompt):
        raise SystemExit(f"no role prompt {prompt}: fill review_prompts.md's {role} template there first")
    with open(prompt, encoding="utf-8") as fh:
        task = fh.read().replace("{N}", g).strip()
    work = os.path.dirname(os.path.abspath(paths.cache))
    out = paths.f(f"{'findings' if role == 'reviewer' else 'verdicts'}_{g}.jsonl")
    check_cmd = _cmd(paths, "check", paths.cache, g, *(["--verdicts"] if role == "challenger" else []))

    P = [f"# {role} bundle — {g}", "", "## 任务", task, ""]
    P += ["## 交付", f"- 产出文件：`{out}`（用一次 Write 写完，UTF-8，中文不转义，JSONL 一行一条）",
          f"- 写完跑只读检查；报错写明了碰到什么、怎么改：用 Edit 只改报错的那几行，再跑，直到输出 OK：", "```", check_cmd, "```", ""]
    if warn:
        P += ["## 主控提示", *[f"- {w}" for w in warn], ""]
    tax = _reference("review_taxonomy.md")
    if tax:
        with open(tax, encoding="utf-8") as fh:
            P += ["## 分类清单（review_taxonomy.md）", fh.read().strip(), ""]
    rs = _load(paths.f(f"rules_{g}.json"), {})
    if rs:
        from .batch import glossary_tsv
        tsv = glossary_tsv({"terms": rs.get("glossary", []), "characters": rs.get("characters", [])})
        if tsv:
            P += ["## 本组词汇表（原文<TAB>译法；= 表示保留原文）", "```", tsv, "```", ""]
        if rs.get("general") or rs.get("rulings"):
            P += ["## 本书病例与裁定（rules_" + g + ".json）", *rs.get("general", []), *rs.get("rulings", []), ""]
        if rs.get("decisions"):
            P += [rs["decisions"].strip(), ""]
    cfg = _load(paths.shared("config.json"), {}) or {}
    red = [r if isinstance(r, str) else (r.get("re", "") + ("（可豁免）" if r.get("waivable") else ""))
           for r in cfg.get("redline", [])]
    if red or cfg.get("settled"):
        P += ["## 红线与定稿（config.json）", "- redline（一个字都不许碰；正则）：" + " · ".join(f"`{x}`" for x in red),
              "- settled（只加不删；正则）：" + " · ".join(f"`{x}`" for x in cfg.get("settled", [])), ""]
    for name in ("POLISH_REDLINES.md", "STYLE_GUIDE.md", "AUTHOR_STYLE.md"):
        p = os.path.join(work, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                P += [f"## {name}", fh.read().strip(), ""]
    flags = {r["text_index"]: r["flags"] for r in _load(paths.f(f"hints_{g}.json"), [])}
    blocks: list[str] = []          # one per segment: flags / pair issues / findings ride under their text
    if role == "reviewer":
        ctx = _load(os.path.join(paths.groups, f"grp_{g}_ctx.json"), [])
        if ctx:
            P += ["## 前文（只读，接语境）", *[f"[{r['text_index']}] {r.get('translated_text') or ''}" for r in ctx], ""]
        pairs = {r["text_index"]: r["issues"] for r in _load(paths.f(f"pairs_{g}.json"), [])}
        src = paths.group_src(g)
        P += [f"## 待审段（{len(src)} 段；盲读 flag {sum(len(v) for v in flags.values())} 条、"
              f"对读问题 {sum(len(v) for v in pairs.values())} 条挂在所属段下）",
              "每段：`### 段号` / `EN:` 源文 / `ZH:` 现译（offending 从这一行原样截取）/ "
              "`FLAG` 盲读标记（id、severity、quote、why）/ `PAIR` 对读问题。", ""]
        for i, r in sorted(src.items()):
            L = [f"### {i}", "EN: " + r["source_text"], "ZH: " + r["translated_text"]]
            L += ["FLAG " + json.dumps(x, ensure_ascii=False) for x in flags.get(i, [])]
            L += ["PAIR " + json.dumps(x, ensure_ascii=False) for x in pairs.get(i, [])]
            blocks.append("\n".join(L) + "\n")
    else:
        ch = [{k: v for k, v in f.items() if not k.startswith("_")} for f in read_jsonl(paths.f(f"challenge_{g}.jsonl"))]
        per = collections.defaultdict(list)
        for f in ch:
            per[int(f["text_index"])].append(f)
        segs = {r["text_index"]: r for r in _load(paths.f(f"segs_{g}.json"), [])}
        P += [f"## 待审 findings（{len(ch)} 条，每条一个 verdict；挂在所属段下）",
              "每段：`### 段号` / `EN:` 源文 / `ZH:` 现译 / `FLAG` 盲读标记 / `FINDING` 待审条目（JSON）。", ""]
        for i in sorted(per):
            r = segs.get(i, {})
            L = [f"### {i}", "EN: " + r.get("source_text", ""), "ZH: " + r.get("translated_text", "")]
            L += ["FLAG " + json.dumps(x, ensure_ascii=False) for x in flags.get(i, [])]
            L += ["FINDING " + json.dumps(x, ensure_ascii=False) for x in per[i]]
            blocks.append("\n".join(L) + "\n")
    # the Read tool returns at most ~25k tokens per call: cut into parts the agent reads in one parallel turn
    parts, cur = [], "\n".join(P) + "\n"
    for blk in blocks:
        if _tokens(cur) + _tokens(blk) > PART_TOKENS and _tokens(cur) > 0 and cur.count("\n### "):
            parts.append(cur)
            cur = f"# {role} bundle — {g}（续）\n\n"
        cur += blk + "\n"
    parts.append(cur)
    base = paths.f(f"bundle_{role}_{g}")
    stale = re.compile(re.escape(os.path.basename(base)) + r"(?:\.\d+)?\.md")   # not bundle_reviewer_g10 for g1
    for old in [f for f in os.listdir(paths.dir) if stale.fullmatch(f)]:
        os.remove(os.path.join(paths.dir, old))
    files = [base + ".md"] if len(parts) == 1 else [f"{base}.{k}.md" for k in range(1, len(parts) + 1)]
    for fp, txt in zip(files, parts):
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(txt)
    return {"bundle": files, "warnings": warn, "chars": sum(map(len, parts)),
            "tokens": [_tokens(t) for t in parts]}


def check_verdicts(paths: Paths, rules: Rules, g: str, path: str | None = None) -> list[str]:
    """Read-only lint of a Challenger's verdicts_<g>.jsonl against challenge_<g>.jsonl: one verdict per
    challenged finding, nothing else; accept/reject/amend only; an amend's text passes the gate; any
    category/severity field is valid. Same resolve() as `final`, so OK here means `final` takes it."""
    import copy
    path = path or paths.f(f"verdicts_{g}.jsonl")
    want = {f["id"]: f for f in read_jsonl(paths.f(f"challenge_{g}.jsonl"))}
    segs = paths.group_src(g)
    errs, seen, tally = [], set(), collections.Counter()
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    for ln, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            v = json.loads(line)
        except ValueError as e:
            errs.append(f"L{ln}: bad JSON ({e})")
            continue
        i = v.get("id") if isinstance(v, dict) else None
        if i not in want:
            errs.append(f"L{ln}: id {i!r} is not in challenge_{g}.jsonl")
            continue
        if i in seen:
            errs.append(f"{i}: duplicate verdict")
            continue
        seen.add(i)
        f = copy.deepcopy(want[i])
        why = resolve(f, v, segs, rules)
        if why.startswith(("bad_verdict", "amend_failed")):
            g_why = why.split(":", 1)[1] if why.startswith("amend_failed") else ""
            errs.append(f"{i}: {why}{gate_detail(f, _seg(segs, f['text_index']), rules, g_why) if g_why else ''}")
        tally[str(v.get("verdict")).strip().lower()] += 1
    missing = [i for i in want if i not in seen]
    if missing:
        errs.append(f"{len(missing)} finding(s) without a verdict: {missing[:20]}")
    print("\n".join(errs) if errs else "OK")
    print(f"[{g}] challenged={len(want)} verdicts={len(seen)} {dict(tally)} errors={len(errs)}")
    return errs


# --------------------------------------------------------------- stats ----
def stats(paths: Paths, groups: list[str]) -> str:
    """Per-stage yield: Blind flags used, gate rejects, Challenger rejects split by
    flag-corroborated / category / severity -> stats.md. Run after the first few groups to
    decide whether a stage (or the Challenger on a tier) is worth its tokens."""
    flags = used = 0
    gate = collections.Counter()
    tot, rej = collections.Counter(), collections.Counter()
    for g in groups:
        fp = paths.f(f"findings_{g}.jsonl")
        if not os.path.exists(fp):
            continue
        F = read_jsonl(fp)
        fl = _flag_ids(paths, g) or set()
        flags += len(fl)
        used += len(fl & {x for f in F for x in (f.get("flags") or [])})
        for r in (read_jsonl(paths.f(f"rejected_{g}.jsonl")) if os.path.exists(paths.f(f"rejected_{g}.jsonl")) else []):
            gate[str(r.get("_reject", "")).split("(")[0].split(":")[0]] += 1
        V = {v["id"]: v for v in read_jsonl(paths.f(f"verdicts_{g}.jsonl"))} if os.path.exists(paths.f(f"verdicts_{g}.jsonl")) else {}
        for f in F:
            if f["id"] in V:
                k = ("flag" if f.get("flags") else "noflag", f.get("category"), int(f.get("severity") or 0))
                tot[k] += 1
                rej[k] += V[f["id"]].get("verdict") == "reject"
    L = [f"# review stats ({len(groups)} groups)", "",
         f"- Blind flags: {flags}, used by a finding: {used}" + (f" ({used / flags:.0%})" if flags else ""),
         "- gate rejects: " + ", ".join(f"{k} {v}" for k, v in gate.most_common()), "",
         "| flag | cat | sev | challenged | rejected | rate |", "|---|---|---|---|---|---|"]
    for k in sorted(tot):
        L.append(f"| {k[0]} | {k[1]} | {k[2]} | {tot[k]} | {rej[k]} | {rej[k] / tot[k]:.1%} |")
    for side in ("flag", "noflag"):
        t = sum(v for k, v in tot.items() if k[0] == side); r = sum(v for k, v in rej.items() if k[0] == side)
        if t:
            L.append(f"| **{side}** | | | {t} | {r} | {r / t:.1%} |")
    txt = "\n".join(L) + "\n"
    with open(paths.f("stats.md"), "w", encoding="utf-8") as f:
        f.write(txt)
    print(txt)
    return txt


def _esc(s) -> str:
    return str(s or "").replace("|", "\\|").replace("\n", " ")


def _write_review_md(path: str, rows: list[dict], title: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {title}，共 {len(rows)} 条，按严重度降序\n\n")
        f.write("勾选方式：把要改的条目 id 列出来，或说「severity 2 以上全改」；主控按 id 生成 apply 文件后 `polish write`。\n\n")
        f.write("| id | 段 | 类/严 | 现译 | 改为 | Reviewer 理由 | Challenger |\n|---|---|---|---|---|---|---|\n")
        for r in rows:
            f.write(f"| {r['id']} | {r['text_index']} | {r['category']}/{r.get('severity', '')} | "
                    f"{_esc(r['offending'])} | {_esc(r['proposed'])} | {_esc(r.get('reason', ''))[:80]} | "
                    f"{_esc(r.get('_verdict_reason', ''))[:80]} |\n")


def leftover(paths: Paths, rules: Rules, groups: list[str]) -> list[dict]:
    """Everything that survived the gate + Challenger (same `resolve` as `final`) but was not
    auto-applied, all groups."""
    rows = []
    for g in groups:
        fp = paths.f(f"findings_{g}.pre.jsonl")
        if not os.path.exists(fp):
            continue
        fs = {f["id"]: f for f in read_jsonl(fp)}
        vs, _ = load_verdicts(paths, g, fs)
        segs = paths.group_src(g)
        mp = paths.f(f"apply_{g}.meta.json")
        applied = set()
        if os.path.exists(mp):
            with open(mp, encoding="utf-8") as f:
                applied = {i for r in json.load(f) for i in r.get("_findings", [])}
        for fid, f in fs.items():
            if fid in applied or resolve(f, vs.get(fid), segs, rules):
                continue
            rows.append(f)
    rows.sort(key=lambda r: (-int(r.get("severity") or 0), int(r["text_index"])))
    return rows


def merge(paths: Paths, groups: list[str], out: str | None = None, rules: Rules | None = None) -> int:
    """Everything that survived the gate + Challenger but was not auto-applied, all groups, one list."""
    rows = leftover(paths, rules or load_rules(paths), groups)
    out = out or paths.f("review_ALL.md")
    _write_review_md(out, rows, f"待过目合并清单（{', '.join(groups)}）")
    tally = dict(collections.Counter("%s/%s" % (r["category"], r.get("severity", "")) for r in rows))
    print(f"merged {len(rows)} -> {out}  {tally}")
    return len(rows)


def pick(paths: Paths, rules: Rules, ids: list[str], groups: list[str], out: str | None = None,
         min_sev: int | None = None, exclude=()) -> int:
    """Turn the human's chosen finding ids (from review_*.md) into one apply file for `batch apply`.
    `min_sev` adds every leftover finding at/above that severity ("severity 2 以上全改");
    `exclude` drops ids the human vetoed."""
    want = set(ids or ())
    if min_sev is not None:
        want |= {f["id"] for f in leftover(paths, rules, groups) if int(f.get("severity") or 0) >= min_sev}
    want -= set(exclude or ())
    chosen = collections.defaultdict(list)
    skipped = []
    for g in groups:
        fp = paths.f(f"findings_{g}.pre.jsonl")
        if not os.path.exists(fp):
            continue
        fs = [f for f in read_jsonl(fp) if f["id"] in want]
        vs, _ = load_verdicts(paths, g, [f["id"] for f in fs])
        segs = paths.group_src(g)
        for f in fs:
            want.discard(f["id"])
            why = resolve(f, vs.get(f["id"]), segs, rules)   # same verdict handling as final / merge
            if why:
                skipped.append((f["id"], why))
                continue
            chosen[int(f["text_index"])].append(f)
    if want:
        print(f"unknown ids: {sorted(want)}")
    proj = cache_io.load_cache(paths.cache)
    cur = {it.text_index: it for it in cache_io.iter_items(proj)}
    rows = []
    for idx, fs in chosen.items():
        it = cur.get(idx)
        if it is None:
            skipped.append((idx, "unknown_index"))
            continue
        text = it.translated_text or ""
        applied = []
        for f in fs:   # the full gate again, on the text this apply file will actually overwrite
            ok, why, new, _ = check(f, {"text_index": idx, "source_text": it.source_text or "",
                                        "translated_text": text}, rules)
            if not ok:
                skipped.append((f["id"], why))
                continue
            text = new
            applied.append(f)
        if applied:
            hard, _ = audit.lint_pair(it.source_text or "", text, idx in rules.tag_exc)
            if hard:
                skipped.append((idx, "tag:" + ",".join(hard)))
                continue
            rows.append({"text_index": idx, "polished_text": text, "_findings": [f["id"] for f in applied],
                         "_patches": [[f["offending"], f["proposed"]] for f in applied]})
    rows.sort(key=lambda r: r["text_index"])
    out = out or paths.f("apply_pick.json")
    write_json(out, [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows])
    write_json(os.path.splitext(out)[0] + ".meta.json", rows)
    print(f"pick: {len(rows)} segment(s) -> {out}" + (f"; skipped {skipped}" if skipped else ""))
    return len(rows)


# ----------------------------------------------------------- benchmark ----
def benchmark(paths: Paths, rules: Rules, baseline: str, lo: int, hi: int) -> dict:
    cur = {it.text_index: it for it in cache_io.iter_items(cache_io.load_cache(paths.cache))}
    old = {it.text_index: it for it in cache_io.iter_items(cache_io.load_cache(baseline))}
    changed, substantive, term_only = [], [], []
    for i in sorted(cur):
        if not (lo <= i <= hi and i in old):
            continue
        c, o = cur[i].translated_text or "", old[i].translated_text or ""
        if c == o:
            continue
        changed.append(i)
        (term_only if rules.normalize(o) == rules.normalize(c) else substantive).append(i)
    res = {"range": [lo, hi], "baseline": baseline, "changed_all": changed, "term_only": term_only,
           "changed": substantive, "count": len(substantive), "count_all": len(changed)}
    write_json(paths.f("benchmark.json"), res)
    print(json.dumps({k: v for k, v in res.items() if k not in ("changed", "changed_all", "term_only")},
                     ensure_ascii=False))
    print("changed:", substantive)
    return res


def _leaked_examples(paths: Paths, rules: Rules) -> set[str]:
    """Target-language strings (≥4 Han chars) sitting in table cells of the checklist/taxonomy files —
    an old translation containing one of them was effectively handed the answer."""
    files = [paths.f(n) for n in rules.leak_files]
    files.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "references", "review_taxonomy.md"))
    out = set()
    for fn in files:
        if not os.path.exists(fn):
            continue
        with open(fn, encoding="utf-8") as f:
            for line in f:
                if not line.startswith("|"):
                    continue
                for cell in line.split("|"):
                    for piece in re.split(r"[／/、；;，,→（）()\s]+", cell):
                        piece = piece.strip("*` ")
                        if len(HAN.findall(piece)) >= 4:
                            out.add(piece)
    return out


def score(paths: Paths, rules: Rules, groups: list[str]) -> str:
    with open(paths.f("benchmark.json"), encoding="utf-8") as f:
        bm = json.load(f)
    changed = set(bm["changed"])
    leak = _leaked_examples(paths, rules)
    lines = []
    for g in groups:
        raw = read_jsonl(paths.f(f"findings_{g}.jsonl"))
        pp = paths.f(f"findings_{g}.pre.jsonl")
        pre_ = read_jsonl(pp) if os.path.exists(pp) else []
        vp = paths.f(f"verdicts_{g}.jsonl")
        verd = {v["id"]: v for v in read_jsonl(vp)} if os.path.exists(vp) else {}
        src = paths.group_src(g)
        in_range = {i for i in changed if i in src}
        leaked = {i for i in in_range if any(ex in src[i]["translated_text"] for ex in leak)}
        clean = in_range - leaked
        found_all = {int(f["text_index"]) for f in raw}
        found_pre = {int(f["text_index"]) for f in pre_}
        acc = lambda f: verd.get(f["id"], {}).get("verdict") in ("accept", "amend")  # noqa: E731
        found_acc = {int(f["text_index"]) for f in pre_ if acc(f)}
        found_ab = {int(f["text_index"]) for f in pre_ if f["category"] in ("A", "B") and acc(f)}
        acc_rate = (sum(1 for f in pre_ if acc(f)) / len(pre_)) if pre_ and verd else None
        fp_ = paths.f(f"flags_{g}.jsonl")
        flagged = {int(x["text_index"]) for x in read_jsonl(fp_)} if os.path.exists(fp_) else None
        pct = lambda a, b: f"{len(a)}/{len(b)} = {len(a) / max(1, len(b)):.0%}"  # noqa: E731
        lines.append(
            f"[{g}] human-changed {len(in_range)} seg ({len(leaked)} leaked via checklist examples) | "
            f"Reviewer {len(raw)} findings/{len(found_all)} seg | gate {len(found_pre)} seg | Challenger {len(found_acc)} seg\n"
            f"     recall(any, gated):      {pct(found_pre & in_range, in_range)}   | leak-free: {pct(found_pre & clean, clean)}\n"
            f"     recall(Challenger ok):   {pct(found_acc & in_range, in_range)}\n"
            f"     recall(A/B ok):          {pct(found_ab & in_range, in_range)}\n"
            f"     Challenger accept rate:  {acc_rate if acc_rate is None else f'{acc_rate:.0%}'} | "
            f"flagged but human left as-is: {len(found_acc - in_range)}\n"
            f"     human-changed, not flagged: {sorted(in_range - found_pre)}"
            + (f"\n     blind-reader flags:      {pct(flagged & in_range, in_range)}   | leak-free: {pct(flagged & clean, clean)}"
               if flagged is not None else ""))
    out = "\n".join(lines)
    print(out)
    with open(paths.f("scores.md"), "a", encoding="utf-8") as f:
        f.write(f"\n## score {datetime.datetime.now():%Y-%m-%d %H:%M}\n```\n{out}\n```\n")
    return out


# ------------------------------------------------------------- inventory ----
_STOP = set("the a an of to in on at for and or but with by from as is was were be been his her its their "
            "he she it they them him this that these those into onto over under out up down off".split())
_WORD = re.compile(r"[A-Za-z][A-Za-z’'\-]+")
_TAGS = re.compile(r"</?[ib]>")


def _han_subs(s, lo=2, hi=6):
    out = set()
    for run in re.findall(r"[一-鿿]+", s):
        for n in range(lo, hi + 1):
            out.update(run[i:i + n] for i in range(len(run) - n + 1))
    return out


def inventory(paths: Paths, lo: int, hi: int, locked: str | None, min_count: int = 2, max_terms: int = 200) -> dict:
    proj = cache_io.load_cache(paths.cache)
    items = [it for it in cache_io.iter_items(proj) if lo <= it.text_index <= hi
             and it.translation_status in (1, 2) and (it.source_text or "").strip()]
    segs = {it.text_index: {"source_text": it.source_text, "translated_text": it.translated_text or ""} for it in items}
    gl = {}
    if locked and os.path.exists(locked):
        with open(locked, encoding="utf-8") as f:
            gl = json.load(f)
    chars = gl.get("characters", [])
    names = {c["canonical"] for c in chars} | {al for c in chars for al in character_names(c)} | \
            {w for c in chars for w in c["canonical"].split()}
    gl_src = {t["src"] for t in gl.get("terms", []) if t.get("src")} - names
    lower_seen = set()
    for it in items:
        lower_seen.update(w for w in _WORD.findall(_TAGS.sub("", it.source_text)) if w[0].islower())
    name_tokens = {w.lower() for n in names for w in n.split()}
    term_segs = collections.defaultdict(set)
    # compiled once: re's own cache holds 512 patterns, so a bigger glossary recompiled every term per segment
    gl_pat = [(t, re.compile(r"(?<![A-Za-z])" + re.escape(t.lower()) + r"(?![A-Za-z])")) for t in gl_src]
    for it in items:
        s = _TAGS.sub("", it.source_text)
        i = it.text_index
        low = s.lower()
        for t, pat in gl_pat:
            if pat.search(low):
                term_segs[t].add(i)
        words = [w.lower() for w in _WORD.findall(s)]
        for n in (2, 3):
            for k in range(len(words) - n + 1):
                ws = words[k:k + n]
                if ws[0] in _STOP or ws[-1] in _STOP or all(w in _STOP for w in ws):
                    continue
                if any(w in name_tokens or w in ("said", "asked", "replied") for w in ws):
                    continue
                term_segs[" ".join(ws)].add(i)
        for w in _WORD.findall(s):
            if (w[0].isupper() and w.lower() not in _STOP and w not in gl_src and w not in names
                    and w.lower() not in lower_seen):
                term_segs[w].add(i)
    terms = sorted(((t, sorted(v)) for t, v in term_segs.items() if len(v) >= min_count),
                   key=lambda kv: (-len(kv[1]), kv[0]))[:max_terms]
    all_subs, seg_subs = collections.Counter(), {}
    for i, sg in segs.items():
        ss = _han_subs(sg["translated_text"])
        seg_subs[i] = ss
        all_subs.update(ss)
    out_terms = []
    for t, idxs in terms:
        cov = collections.Counter()
        for i in idxs:
            cov.update(seg_subs.get(i, ()))
        hints = {sub: [i for i in idxs if sub in seg_subs[i]] for sub, c in cov.most_common(60)
                 if c >= max(2, len(idxs) * 0.5) and c / all_subs[sub] >= 0.6}
        keep = {}
        for sub in sorted(hints, key=len, reverse=True):
            if not any(sub in k and sub != k for k in keep):
                keep[sub] = hints[sub]
        out_terms.append({"src": t, "count": len(idxs), "segments": idxs, "hints": dict(list(keep.items())[:4])})
    sent_segs = collections.defaultdict(list)
    for it in items:
        for sent in re.split(r"(?<=[.!?])\s+", _TAGS.sub("", it.source_text)):
            sent = sent.strip().strip("“”\"")
            if len(_WORD.findall(sent)) >= 6:
                sent_segs[sent].append(it.text_index)
    callbacks = [{"source": s, "segments": [{"text_index": i, "translated_text": segs[i]["translated_text"]} for i in v]}
                 for s, v in sent_segs.items() if len(set(v)) >= 2]
    inv = {"range": [lo, hi], "terms": out_terms, "callbacks": callbacks,
           "segments": {str(k): v for k, v in segs.items()}}
    op = paths.f("inventory.json")
    write_json(op, inv)
    print(json.dumps({"range": [lo, hi], "segments": len(segs), "terms": len(out_terms),
                      "callbacks": len(callbacks), "out": op}, ensure_ascii=False))
    return inv


# ------------------------------------------------------------------ log ----
def log(paths: Paths, stage: str, group: str | None, model: str | None, agent: str | None,
        file: str | None, note: str | None = None, tokens: int | None = None, segments: int | None = None) -> dict:
    row = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "stage": stage, "group": group,
           "model": model, "agent": agent, "file": file}
    if tokens:
        row["tokens"] = tokens
    if segments:
        row["segments"] = segments
    if file and os.path.exists(file):
        if file.endswith(".jsonl"):
            rows = read_jsonl(file)
        else:
            with open(file, encoding="utf-8") as f:
                rows = json.load(f)
        row["count"] = len(rows)
        if stage in ("apply", "revert"):
            row["finding_ids"] = [i for r in rows for i in r.get("_findings", [])]
    if note:
        row["note"] = note
    os.makedirs(paths.dir, exist_ok=True)
    append_jsonl(paths.f("review_log.jsonl"), [row])
    print(json.dumps(row, ensure_ascii=False))
    return row


# ------------------------------------------------- external reviewers ----
def _clamp_sev(x) -> int:
    """An outside reviewer's severity on our 1-3 scale: 4 / 5 / "9" -> 3, anything non-numeric -> 1.
    (The gate only takes 1/2/3; passed through, their gravest findings would be the ones rejected.)"""
    try:
        return max(1, min(3, int(float(x))))
    except (TypeError, ValueError, OverflowError):
        return 1


def import_findings(paths: Paths, src: str, group: str, source: str = "external") -> int:
    """Another reviewer's findings (Codex, a human, a second model) -> findings_<group>.jsonl so they
    go through the same gate (`pre`) as ours. Rows need text_index + offending + proposed;
    severity is clamped to 1-3; category defaults to A for meaning (sev>=2) else C; ids become <group>-NNN."""
    rows = read_jsonl(src) if src.endswith(".jsonl") else json.load(open(src, encoding="utf-8"))
    out, skipped = [], 0
    for n, r in enumerate(rows, 1):
        ti = r.get("text_index", r.get("i"))
        off = r.get("offending") or r.get("current")
        prop = r.get("proposed") or r.get("fix") or r.get("replacement")
        if ti is None or not off or not prop:
            skipped += 1          # e.g. a prose "suggestion" with no exact replacement: hand it to a human
            continue
        sev = _clamp_sev(r.get("severity") or r.get("sev"))
        cat = r.get("category") if r.get("category") in ("A", "B", "C", "D") else ("A" if sev >= 2 else "C")
        out.append({"id": f"{group}-{n:03d}", "text_index": int(ti), "category": cat,
                    "severity": sev, "offending": off, "proposed": prop,
                    "reason": r.get("reason") or r.get("issue") or "", "source": source,
                    **{k: r[k] for k in ("source_evidence", "latin_change") if r.get(k)}})
    os.makedirs(paths.dir, exist_ok=True)
    write_jsonl(paths.f(f"findings_{group}.jsonl"), out)
    print(f"imported {len(out)}/{len(rows)} finding(s) from {source} -> findings_{group}.jsonl"
          + (f"; {skipped} without an exact offending/proposed pair skipped (review those by hand)" if skipped else ""))
    return len(out)


def dual_merge(cache: str, files: list[str], out: str) -> dict:
    """Independent reviewers' issue lists ({i|text_index, issue, fix, sev, cat}; reviewer = file name prefix)
    -> one editor input per segment with every issue and an `agree` count. Segments two reviewers both
    flagged come first: they are nearly always real; single-reviewer issues need checking."""
    proj = cache_io.load_cache(cache)
    cur = {it.text_index: it for it in cache_io.iter_items(proj)}
    per: dict[int, list] = collections.defaultdict(list)
    for p in files:
        by = os.path.basename(p).split("_")[0]
        for r in read_jsonl(p):
            ti = int(r.get("i", r.get("text_index")))
            per[ti].append({"by": r.get("by", by), **{k: r[k] for k in ("cat", "sev", "issue", "fix") if k in r}})
    rows = []
    for ti, iss in per.items():
        it = cur.get(ti)
        if it is None:
            continue
        rows.append({"i": ti, "en": it.source_text or "", "current": it.translated_text or "",
                     "agree": len({x["by"] for x in iss}), "maxsev": max(_clamp_sev(x.get("sev")) for x in iss),
                     "issues": iss})
    rows.sort(key=lambda r: (-r["agree"], -r["maxsev"], r["i"]))
    write_json(out, rows)
    rep = {"segments": len(rows), "findings": sum(len(r["issues"]) for r in rows),
           "agree>1": sum(r["agree"] > 1 for r in rows), "sev>=2": sum(r["maxsev"] >= 2 for r in rows)}
    print(json.dumps(rep, ensure_ascii=False) + f" -> {out}")
    return rep


def ledger(paths: Paths) -> str:
    """Token / segment cost per stage from review_log.jsonl rows that carry --tokens."""
    p = paths.f("review_log.jsonl")
    rows = read_jsonl(p) if os.path.exists(p) else []
    agg = collections.defaultdict(lambda: {"agents": 0, "tokens": 0, "segments": 0})
    for r in rows:
        if r.get("tokens"):
            a = agg[(r["stage"], r.get("model") or "")]
            a["agents"] += 1
            a["tokens"] += int(r["tokens"])
            a["segments"] += int(r.get("segments") or 0)
    L = ["| stage | model | agents | tokens | segments | tokens/seg |", "|---|---|---|---|---|---|"]
    for (st, m), a in sorted(agg.items()):
        per = f"{a['tokens'] / a['segments']:.0f}" if a["segments"] else ""
        L.append(f"| {st} | {m} | {a['agents']} | {a['tokens']:,} | {a['segments']} | {per} |")
    tot = sum(a["tokens"] for a in agg.values())
    L.append(f"| **total** | | {sum(a['agents'] for a in agg.values())} | {tot:,} | | |")
    txt = "\n".join(L) + "\n"
    print(txt)
    return txt


# ------------------------------------------------------------------ CLI ----
def main(argv=None):
    ap = argparse.ArgumentParser(description="Adversarial review: gate / merge / score / inventory / benchmark")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, files=None, groups=None):
        p.add_argument("cache")
        p.add_argument("--dir", help="review root (default <cache dir>/review)")
        p.add_argument("--run", help="this pass's subdirectory of the root (e.g. ch11-end): keeps runs apart")
        if files:
            p.add_argument("files", nargs="+", metavar=files)
        if groups:
            p.add_argument("groups", nargs="+", metavar="GROUP")

    b = sub.add_parser("benchmark", help="segments a human changed since a snapshot -> benchmark.json")
    common(b)
    b.add_argument("--baseline", required=True, help="older cache.json (e.g. a .bak.* copy)")
    b.add_argument("--range", required=True, metavar="A-B")

    inv = sub.add_parser("inventory", help="term inventory for the consistency auditor -> inventory.json")
    common(inv)
    inv.add_argument("--range", required=True, metavar="A-B")
    inv.add_argument("--locked", help="glossary.locked.json (default <cache dir>/glossary.locked.json)")
    inv.add_argument("--min-count", type=int, default=2)
    inv.add_argument("--max-terms", type=int, default=200)

    ck = sub.add_parser("check", help="read-only lint of a Reviewer's findings_X.jsonl (brief rules + gate); exit 1 on errors")
    common(ck, groups=True)
    ck.add_argument("--file", help="file to check (default <review dir>/findings_<GROUP>.jsonl, or verdicts_ with --verdicts; one group only)")
    ck.add_argument("--verdicts", action="store_true", help="check a Challenger's verdicts_X.jsonl against challenge_X.jsonl instead")
    bu = sub.add_parser("bundle", help="one read-once file for a group's Reviewer/Challenger (runs hints+coverage / pre+segs first)")
    common(bu)
    bu.add_argument("group")
    bu.add_argument("--role", choices=ROLES, required=True)
    bu.add_argument("--prompt", help="role prompt (default <review root>/prompts/<role>.md; {N} -> group)")
    bu.add_argument("--mode", choices=MODES, default="slim", help="challenger: segs mode (default slim)")
    bu.add_argument("--strict", action="store_true",
                    help="refuse (MISSING <role>…, exit 1) when the stage before left no complete output")
    common(sub.add_parser("pre", help="mechanical gate -> findings_X.pre.jsonl + rejected_X.jsonl"), files="FINDINGS_JSONL")
    sg = sub.add_parser("segs", help="findings + segments the Challenger needs -> challenge_X.jsonl / segs_X.json")
    common(sg, files="FINDINGS_PRE_JSONL")
    sg.add_argument("--mode", choices=MODES,
                    help="all (default): challenge everything; tier: = --tier; slim: challenge every A/B, "
                         "auto-accept flagged C/D (they go to the human list), challenge unflagged C/D")
    sg.add_argument("--tier", action="store_true",
                    help="(v1.13) auto-accept Blind-flag-corroborated findings below --min-sev (verdicts_X.auto.jsonl)")
    sg.add_argument("--min-sev", type=int, default=3, help="with --tier: flagged findings at/above this still go to the Challenger")
    sg.add_argument("--sample", type=float, default=0.05, help="with --tier: fraction of auto findings still challenged (spot check)")
    rs = sub.add_parser("rules", help="per-group slice of glossary + rulings -> rules_X.json")
    common(rs, groups=True)
    rs.add_argument("--locked", help="glossary.locked.json (default <cache dir>/glossary.locked.json)")
    rs.add_argument("--examples", nargs="+", help="rulings files (default <review dir>/EXAMPLES.md)")
    common(sub.add_parser("stats", help="per-stage yield (flags used, gate/Challenger rejects by tier) -> stats.md"), groups=True)
    common(sub.add_parser("blind", help="target-only copy of groups for the Blind Reader -> groups/blind_X.json"), groups=True)
    common(sub.add_parser("hints", help="validate Blind Reader flags -> hints_X.json for the Reviewer"), files="FLAGS_JSONL")
    cv = sub.add_parser("coverage", help="Pair Reader's read_X.jsonl: finished, quotes verbatim -> pairs_X.json + coverage.json; exit 1 on errors")
    common(cv, groups=True)
    cv.add_argument("--todo", action="store_true", help="instead: write groups/read_X.json, the segments still to read in their current wording")
    common(sub.add_parser("artifacts", help="does every stage's output exist and is it complete? exit 1 names what is missing"), groups=True)
    common(sub.add_parser("final", help="merge verdicts -> apply_X.json (A/B) + review_X.md (C/D)"), groups=True)
    m = sub.add_parser("merge", help="all groups' leftover C/D -> review_ALL.md")
    common(m, groups=True)
    m.add_argument("--out")
    pk = sub.add_parser("pick", help="chosen finding ids -> apply_pick.json for `polish write`")
    common(pk, groups=True)
    pk.add_argument("--ids", nargs="*", default=[])
    pk.add_argument("--min-sev", type=int, help="also every leftover finding with severity >= N")
    pk.add_argument("--exclude", nargs="*", default=[], help="ids to leave out")
    pk.add_argument("--out")
    im = sub.add_parser("import", help="another reviewer's findings (Codex/human) -> findings_<group>.jsonl for `pre`")
    common(im)
    im.add_argument("file")
    im.add_argument("--group", required=True)
    im.add_argument("--source", default="external")
    dm = sub.add_parser("dual-merge", help="independent reviewers' issue lists -> one editor input (agree count)")
    dm.add_argument("cache")
    dm.add_argument("files", nargs="+")
    dm.add_argument("--out", required=True)
    common(sub.add_parser("ledger", help="tokens per stage from review_log.jsonl"))
    common(sub.add_parser("score", help="recall/precision on benchmark groups"), groups=True)
    lg = sub.add_parser("log", help="append a provenance row to review_log.jsonl")
    common(lg)
    lg.add_argument("--stage", required=True)
    lg.add_argument("--group")
    lg.add_argument("--model")
    lg.add_argument("--agent")
    lg.add_argument("--file")
    lg.add_argument("--note")
    lg.add_argument("--tokens", type=int, help="the agent's total tokens (from its completion notice)")
    lg.add_argument("--segments", type=int, help="segments it handled")

    a = ap.parse_args(argv)
    if getattr(a, "dir", None) == "" or getattr(a, "run", None) == "":
        ap.error("--dir / --run is empty (an unset shell variable?): refusing to fall back to the project's own review directory")
    if a.cmd == "dual-merge":
        dual_merge(a.cache, a.files, a.out)
        return 0
    paths = Paths(a.cache, a.dir, a.run)
    if a.cmd == "log":
        log(paths, a.stage, a.group, a.model, a.agent, a.file, a.note, a.tokens, a.segments)
        return 0
    if a.cmd == "ledger":
        ledger(paths)
        return 0
    if a.cmd == "import":
        import_findings(paths, a.file, a.group, a.source)
        return 0
    if a.cmd == "coverage":
        os.makedirs(paths.groups, exist_ok=True)
        if a.todo:
            read_todo(paths, a.groups)
            return 0
        return 1 if coverage(paths, a.groups) else 0
    if a.cmd == "artifacts":
        return 1 if any(artifacts(paths, a.groups).values()) else 0
    rules = load_rules(paths, getattr(a, "locked", None))
    if a.cmd == "check":   # read-only: before anything below creates directories
        if a.file and len(a.groups) != 1:
            ap.error("--file takes exactly one GROUP")
        fn = check_verdicts if a.verdicts else check_file
        return 1 if sum(len(fn(paths, rules, g, a.file)) for g in a.groups) else 0
    if a.cmd == "bundle":
        r = bundle(paths, a.group, a.role, a.prompt, a.mode, a.strict)
        if r.get("missing"):
            print(f"MISSING {' '.join(r['missing'])}  [{a.group}]: no complete output from the stage before; nothing written")
            return 1
        for w in r["warnings"]:
            print("WARN", w)
        print("BUNDLE " + " ".join(r["bundle"]) + f"  ({len(r['bundle'])} file(s), ~{sum(r['tokens'])} tokens: Read them all in one turn)"
              if r["bundle"] else f"NOTHING_TO_CHALLENGE [{a.group}]: every finding was auto-accepted or gated out; no Challenger needed")
        return 0
    if a.cmd in ("benchmark", "inventory"):
        try:
            lo, hi = (int(x) for x in a.range.split("-", 1))
        except ValueError:
            ap.error(f"bad --range {a.range!r}")
    os.makedirs(paths.dir, exist_ok=True)
    if a.cmd == "benchmark":
        benchmark(paths, rules, a.baseline, lo, hi)
    elif a.cmd == "inventory":
        locked = a.locked or os.path.join(os.path.dirname(os.path.abspath(a.cache)), "glossary.locked.json")
        inventory(paths, lo, hi, locked, a.min_count, a.max_terms)
    elif a.cmd == "pre":
        pre(paths, rules, [_group_file(paths, f, "findings_{}.jsonl") for f in a.files])
    elif a.cmd == "segs":
        a.files = [_group_file(paths, f, "findings_{}.pre.jsonl") for f in a.files]
        if a.mode and a.tier and a.mode != "tier":
            ap.error("--tier conflicts with --mode " + a.mode)
        segs_for(paths, a.files, a.tier, a.min_sev, a.sample, a.mode)
    elif a.cmd == "rules":
        locked = a.locked or os.path.join(os.path.dirname(os.path.abspath(a.cache)), "glossary.locked.json")
        rules_slice(paths, a.groups, locked, a.examples or [paths.shared("EXAMPLES.md")])
    elif a.cmd == "stats":
        stats(paths, a.groups)
    elif a.cmd == "blind":
        blind(paths, a.groups)
    elif a.cmd == "hints":
        hints(paths, a.files)
    elif a.cmd == "final":
        final(paths, rules, a.groups)
    elif a.cmd == "merge":
        merge(paths, a.groups, a.out, rules)
    elif a.cmd == "pick":
        if not a.ids and a.min_sev is None:
            ap.error("pick needs --ids and/or --min-sev")
        pick(paths, rules, a.ids, a.groups, a.out, a.min_sev, a.exclude)
    elif a.cmd == "score":
        score(paths, rules, a.groups)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

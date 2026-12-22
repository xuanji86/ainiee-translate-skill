"""Two model families judge every review finding; they negotiate until they agree (v1.23).

Why (Kobayashi Maru, 2026-12): judging after write-back meant re-editing text that later passes had
already changed (96 of 703 rewrites no longer found as written, 2 agreed fixes blocked as "reverts_fix");
Opus judging Opus's own rewrites kept 95% of them while Codex disagreed with 318 of 703; every round
was a hand-written prompt with its own field names. Here the judging happens before anything is
written, each finding is judged by the family that did not propose it (plus the Challenger), and one
format carries every round.

Flow per review run (files under <review root>[/<run>]/, groups as in `review`):

  review segs  ...              -> challenge_G.jsonl / segs_G.json    (unchanged)
  Opus Challenger               -> verdicts_G.jsonl                   (unchanged)
  dual judge-pack  CACHE G...   -> dual/judge_G.md (+ .json): the same findings for Codex
  dual run-codex   dual/judge_G.md ...                                (run it in the background)
                                -> verdicts_G.codex.jsonl
  dual merge       CACHE G...   -> dual/state_G.json: agreed / open per finding
  loop, sides alternating (codex first), until `merge`/`collect` report open=0 or --max-rounds:
    dual neg-pack    CACHE --side codex|opus G...  -> dual/neg_<side>_r<N>_G.md (+ .json)
    (Codex: run-codex; Opus: one worker per file, see references/dual_review.md)
    dual neg-collect CACHE --side codex|opus G...  <- dual/neg_<side>_r<N>_G.jsonl
  dual finish      CACHE G...   -> verdicts_G.dual.jsonl (agreed + tie-broken), which `review final`
                                   prefers; an agreed C/D is applied like an A/B
  batch apply ... --source dual

After the write-back, Codex reads the finished text against the source on its own (it does not just judge
other people's findings; Homecoming: 44 raised on the final text, 43 held up):

  dual read-pack   CACHE [--group cx]   -> dual/read_cx-<k>.{txt,md}: the current translation, 200 segments each
  dual run-codex   dual/read_cx-*.md    -> dual/read_cx-<k>.jsonl, problems only + an end row
  dual read-collect CACHE [--group cx]  -> findings_cx.jsonl; refuses while any part is unfinished
  then group cx: Opus Challenger, `dual merge --proposer codex`, negotiation, finish, final, apply

Findings Codex proposed (`review import --source codex`): `merge --proposer codex` counts the
finding itself as Codex's accept, so only the Opus Challenger judges it and the disagreements
go into the same negotiation.

A position is {"verdict": accept|reject|amend, "amended": "...", "reason": "..."}; amend's text
replaces the finding's `proposed`, exactly as a Challenger amend does. Two positions agree when the
verdict is the same and, for amend, the text is the same. At the round limit the smaller change
wins: reject (keep the current text) over accept over amend.
"""
import argparse
import json
import os
import subprocess

from . import cache_io
from .batch import parse_range
from .review import Paths, import_findings, read_jsonl, read_ledger, write_jsonl, write_json, _reference

SIDES = ("opus", "codex")
VERDICTS = ("accept", "reject", "amend")
TEMPLATE = "dual_prompts.md"
MAX_ROUNDS = 4


def _other(side: str) -> str:
    return "codex" if side == "opus" else "opus"


def pos(v: dict | None) -> dict | None:
    """A verdict row -> a position; None if it is not a valid one."""
    if not v:
        return None
    verdict = str(v.get("verdict", "")).strip().lower()
    if verdict not in VERDICTS:
        return None
    amended = (v.get("amended") or "").strip() if verdict == "amend" else ""
    if verdict == "amend" and not amended:
        return None
    return {"verdict": verdict, "amended": amended, "reason": v.get("reason", "") or ""}


def same(a: dict | None, b: dict | None) -> bool:
    return bool(a and b and a["verdict"] == b["verdict"] and a["amended"] == b["amended"])


def tiebreak(a: dict, b: dict) -> dict:
    """The smaller change wins: reject (the text stays) > accept (the gated proposal) > amend."""
    rank = {"reject": 0, "accept": 1, "amend": 2}
    return min((a, b), key=lambda p: rank[p["verdict"]])


# ------------------------------------------------------------ templates ----
def _template(section: str) -> str:
    p = _reference(TEMPLATE)
    if not p:
        raise SystemExit(f"references/{TEMPLATE} not found")
    with open(p, encoding="utf-8") as fh:
        text = fh.read()
    head = f"## {section}\n"
    if head not in text:
        raise SystemExit(f"{TEMPLATE} has no '## {section}' section")
    body = text.split(head, 1)[1]
    return body.split("\n## ", 1)[0].strip() + "\n"


def _fill(tpl: str, **kw) -> str:
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", v)
    return tpl


def _book_files(paths: Paths, g: str) -> str:
    work = os.path.dirname(os.path.abspath(paths.cache))
    files = [os.path.join(work, "user_prompt.md"), os.path.join(work, "BOOK_BIBLE.md"), os.path.join(work, "AUTHOR_STYLE.md"),
             paths.shared(f"rules_{g}.json"), os.path.join(work, "decisions.json")]
    return "\n".join(f"- {p}" for p in files if os.path.exists(p))


def _segs(paths: Paths, g: str) -> dict[int, dict]:
    p = paths.f(f"segs_{g}.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return {int(r["text_index"]): r for r in json.load(fh)}
    return paths.group_src(g)


def _finding_row(f: dict, segs: dict) -> dict:
    s = segs.get(int(f["text_index"]), {})
    return {"id": f["id"], "i": int(f["text_index"]), "en": s.get("source_text", ""), "zh": s.get("translated_text", ""),
            "offending": f["offending"], "proposed": f["proposed"], "category": f.get("category"),
            "severity": f.get("severity"), "reason": f.get("reason", "")}


# --------------------------------------------------------------- judge ----
def judge_pack(paths: Paths, groups: list[str]) -> list[str]:
    """challenge_G.jsonl -> dual/judge_G.{json,md} for Codex; its answer goes to verdicts_G.codex.jsonl."""
    os.makedirs(paths.f("dual"), exist_ok=True)
    tpl, out = _template("JUDGE"), []
    for g in groups:
        cp = paths.f(f"challenge_{g}.jsonl")
        if not os.path.exists(cp):
            print(f"[{g}] no challenge_{g}.jsonl (run `review segs` first), skip")
            continue
        fs, segs = read_jsonl(cp), _segs(paths, g)
        if not fs:
            print(f"[{g}] nothing to judge")
            continue
        inp = paths.f(f"dual/judge_{g}.json")
        write_json(inp, [_finding_row(f, segs) for f in fs])
        md = paths.f(f"dual/judge_{g}.md")
        with open(md, "w", encoding="utf-8") as fh:
            fh.write(_fill(tpl, FILES=_book_files(paths, g), INPUT=inp, OUTPUT=paths.f(f"verdicts_{g}.codex.jsonl"),
                           N=str(len(fs))))
        out.append(md)
        print(f"[{g}] judge {len(fs)} -> {md}")
    return out


# --------------------------------------------------------------- state ----
def _state_path(paths: Paths, g: str) -> str:
    return paths.f(f"dual/state_{g}.json")


def load_state(paths: Paths, g: str) -> dict:
    with open(_state_path(paths, g), encoding="utf-8") as fh:
        return json.load(fh)


def _save_state(paths: Paths, g: str, st: dict) -> None:
    write_json(_state_path(paths, g), st)


def _counts(st: dict) -> dict:
    n = {"agreed": 0, "open": 0}
    for r in st["items"].values():
        n[r["status"]] += 1
    return n


def merge(paths: Paths, groups: list[str], proposer: str | None = None) -> dict:
    """Opus (verdicts_G.jsonl) vs Codex (verdicts_G.codex.jsonl, or the proposer's implicit accept)
    -> dual/state_G.json. Exit status (via the returned counts) is non-zero while any judge is missing."""
    os.makedirs(paths.f("dual"), exist_ok=True)
    total = {"agreed": 0, "open": 0, "missing": 0}
    for g in groups:
        fs = read_jsonl(paths.f(f"challenge_{g}.jsonl"))
        sides = {"opus": {v["id"]: v for v in read_jsonl(paths.f(f"verdicts_{g}.jsonl"))}
                 if os.path.exists(paths.f(f"verdicts_{g}.jsonl")) else {}}
        if proposer == "codex":
            sides["codex"] = {f["id"]: {"verdict": "accept", "reason": "proposer (Codex finding)"} for f in fs}
        else:
            cp = paths.f(f"verdicts_{g}.codex.jsonl")
            sides["codex"] = {v["id"]: v for v in read_jsonl(cp)} if os.path.exists(cp) else {}
        items, missing = {}, []
        for f in fs:
            p = {s: pos(sides[s].get(f["id"])) for s in SIDES}
            if not all(p.values()):
                missing.append(f["id"] + ":" + ",".join(s for s in SIDES if not p[s]))
                continue
            agreed = same(p["opus"], p["codex"])
            items[f["id"]] = {"status": "agreed" if agreed else "open", "positions": p, "rounds": [],
                              "final": p["opus"] if agreed else None, "by": "both" if agreed else None}
        st = {"group": g, "proposer": proposer, "items": items}
        _save_state(paths, g, st)
        n = _counts(st)
        total["agreed"] += n["agreed"]
        total["open"] += n["open"]
        total["missing"] += len(missing)
        print(f"[{g}] agreed={n['agreed']} open={n['open']}" + (f"  MISSING verdicts: {missing[:8]}" if missing else ""))
    return total


# ----------------------------------------------------------- negotiate ----
def _round(st: dict) -> int:
    return 1 + max((len(r["rounds"]) for r in st["items"].values() if r["status"] == "open"), default=0)


def neg_pack(paths: Paths, groups: list[str], side: str) -> list[str]:
    """The open items of each group, for `side` to answer -> dual/neg_<side>_r<N>_G.{json,md}."""
    tpl, out = _template("NEGOTIATE"), []
    for g in groups:
        st = load_state(paths, g)
        open_ = {k: r for k, r in st["items"].items() if r["status"] == "open"}
        if not open_:
            print(f"[{g}] nothing open")
            continue
        n = _round(st)
        fs = {f["id"]: f for f in read_jsonl(paths.f(f"challenge_{g}.jsonl"))}
        segs = _segs(paths, g)
        rows = []
        for k, r in open_.items():
            row = _finding_row(fs[k], segs)
            row.update({"you": r["positions"][side], "other": r["positions"][_other(side)],
                        "history": r["rounds"]})
            rows.append(row)
        inp = paths.f(f"dual/neg_{side}_r{n}_{g}.json")
        write_json(inp, rows)
        md = paths.f(f"dual/neg_{side}_r{n}_{g}.md")
        with open(md, "w", encoding="utf-8") as fh:
            fh.write(_fill(tpl, FILES=_book_files(paths, g), INPUT=inp, OUTPUT=inp[:-5] + ".jsonl",
                           N=str(len(rows)), ROUND=str(n),
                           OTHER="Claude Opus" if side == "codex" else "Codex"))
        out.append(md)
        print(f"[{g}] round {n}: {len(rows)} open for {side} -> {md}")
    return out


def neg_collect(paths: Paths, groups: list[str], side: str) -> dict:
    """Read `side`'s answers for the current round and update each group's state. Raises SystemExit
    listing what is missing or malformed instead of guessing."""
    total, errors = {"agreed": 0, "open": 0}, []
    for g in groups:
        st = load_state(paths, g)
        open_ = {k for k, r in st["items"].items() if r["status"] == "open"}
        if not open_:
            continue
        n = _round(st)
        rp = paths.f(f"dual/neg_{side}_r{n}_{g}.jsonl")
        if not os.path.exists(rp):
            errors.append(f"[{g}] no {os.path.basename(rp)}")
            continue
        ans = {}
        for a in read_jsonl(rp):
            if a.get("id") in ans:
                errors.append(f"[{g}] {a.get('id')}: answered twice")
            ans[a.get("id")] = a
        for k in sorted(open_):
            a, r = ans.get(k), st["items"][k]
            if not a:
                errors.append(f"[{g}] {k}: no answer")
                continue
            stance = str(a.get("stance", "")).strip().lower()
            if stance == "agree":
                p = r["positions"][_other(side)]
            elif stance == "hold":
                p = pos(a)
                if not p:
                    errors.append(f"[{g}] {k}: hold needs verdict accept|reject|amend (+ amended)")
                    continue
            else:
                errors.append(f"[{g}] {k}: stance must be agree|hold, got {a.get('stance')!r}")
                continue
            r["rounds"].append({"round": n, "side": side, "stance": stance, "note": a.get("reason", "") or a.get("note", "")})
            r["positions"][side] = p
            if same(r["positions"]["opus"], r["positions"]["codex"]):
                r.update(status="agreed", final=p, by=f"{side} r{n}" if stance == "agree" else f"converged r{n}")
        _save_state(paths, g, st)
        c = _counts(st)
        total["agreed"] += c["agreed"]
        total["open"] += c["open"]
        print(f"[{g}] after {side} r{n}: agreed={c['agreed']} open={c['open']}")
    if errors:
        raise SystemExit("neg-collect: fix these and rerun (state of the groups above is saved):\n  " + "\n  ".join(errors))
    return total


def finish(paths: Paths, groups: list[str], max_rounds: int = MAX_ROUNDS, force: bool = False) -> dict:
    """-> verdicts_G.dual.jsonl. Items still open after `max_rounds` rounds take the smaller change;
    before that, `finish` refuses unless --force."""
    total = {"agreed": 0, "tiebreak": 0}
    for g in groups:
        st = load_state(paths, g)
        open_ = [k for k, r in st["items"].items() if r["status"] == "open"]
        if open_ and _round(st) <= max_rounds and not force:
            raise SystemExit(f"[{g}] {len(open_)} still open after {_round(st) - 1} round(s) "
                             f"(limit {max_rounds}): negotiate on, or pass --force")
        rows = []
        for k, r in st["items"].items():
            if r["status"] == "open":
                p, by = tiebreak(r["positions"]["opus"], r["positions"]["codex"]), "tiebreak"
                total["tiebreak"] += 1
            else:
                p, by = r["final"], r["by"]
                total["agreed"] += 1
            rows.append({"id": k, "verdict": p["verdict"], **({"amended": p["amended"]} if p["verdict"] == "amend" else {}),
                         "reason": p["reason"], "dual": True, "by": by})
        write_jsonl(paths.f(f"verdicts_{g}.dual.jsonl"), rows)
        print(f"[{g}] -> verdicts_{g}.dual.jsonl ({len(rows)} verdicts, tiebreak {sum(r['by'] == 'tiebreak' for r in rows)})")
    return total


# --------------------------------------------- Codex reads the final text ----
def read_pack(paths: Paths, group: str = "cx", size: int = 200, rng: tuple[int, int] | None = None) -> list[str]:
    """The translated text as it stands in the cache -> dual/read_<group>-<k>.txt (EN/ZH) + .md (prompt), and
    dual/read_<group>.json listing the parts for `read_collect`."""
    if os.path.exists(paths.f(f"findings_{group}.jsonl")) or os.path.exists(paths.f(f"dual/read_{group}.json")):
        raise SystemExit(f"group {group} already has a read in {paths.dir}: pass another --group (cx2, …)")
    items = [it for it in cache_io.iter_items(cache_io.load_cache(paths.cache))
             if int(it.translation_status) in (1, 2) and (it.source_text or "").strip()
             and (not rng or rng[0] <= it.text_index <= rng[1])]
    if not items:
        raise SystemExit("nothing translated in that range")
    os.makedirs(paths.f("dual"), exist_ok=True)
    tpl, parts = _template("READ"), []
    for k, a in enumerate(range(0, len(items), size), 1):
        chunk = items[a:a + size]
        base = paths.f(f"dual/read_{group}-{k}")
        with open(base + ".txt", "w", encoding="utf-8") as fh:
            fh.write("\n".join(f"# {it.text_index}\nEN {it.source_text}\nZH {it.translated_text}\n" for it in chunk))
        with open(base + ".md", "w", encoding="utf-8") as fh:
            fh.write(_fill(tpl, FILES=_book_files(paths, group), INPUT=base + ".txt", OUTPUT=base + ".jsonl",
                           N=str(len(chunk)), LAST=str(chunk[-1].text_index)))
        parts.append({"out": base + ".jsonl", "last": chunk[-1].text_index})
        print(f"[{group}-{k}] {len(chunk)} segments ({chunk[0].text_index}-{chunk[-1].text_index}) -> {base}.md")
    write_json(paths.f(f"dual/read_{group}.json"), parts)
    return [p["out"][:-6] + ".md" for p in parts]


def read_collect(paths: Paths, group: str = "cx") -> int:
    """Every part's problems -> findings_<group>.jsonl (source codex). Raises SystemExit naming the parts
    that have no output or no matching end row: a missing file is not a clean read."""
    with open(paths.f(f"dual/read_{group}.json"), encoding="utf-8") as fh:
        parts = json.load(fh)
    rows, errors = [], []
    for p in parts:
        got, why = read_ledger(p["out"], p["last"])
        if why:
            errors.append(f"{os.path.basename(p['out'])}: {why}")
        rows += [r for _, r in got]
    if errors:
        raise SystemExit("read-collect: run codex again on these parts, nothing imported:\n  " + "\n  ".join(errors))
    merged = paths.f(f"dual/read_{group}.jsonl")
    write_jsonl(merged, rows)
    return import_findings(paths, merged, group, "codex")


# ------------------------------------------------------------- runner -----
def _workdir(prompt: str) -> str:
    """The directory codex may write in (workspace-write = this directory and below). Prompts live in
    <review dir>/dual/ but a judge's verdicts go to <review dir>/ itself, so a dual/ prompt runs one level up."""
    d = os.path.dirname(os.path.abspath(prompt))
    return os.path.dirname(d) if os.path.basename(d) == "dual" else d


def run_codex(prompts: list[str], codex: str | None = None, workdir: str | None = None,
              model: str | None = None, effort: str = "high") -> int:
    """Run `codex exec` on each prompt file in parallel (stdin = the file). Logs next to the prompt.
    Meant to be started in the background by the main agent, which is told when it exits."""
    codex = codex or os.environ.get("CODEX_BIN") or os.path.expanduser("~/.local/bin/codex")
    procs = []
    for p in prompts:
        base = p[:-3] if p.endswith(".md") else p
        cmd = [codex, "exec", "--skip-git-repo-check", "-C", workdir or _workdir(p), "-s", "workspace-write",
               *(["-m", model] if model else []), "-c", f"model_reasoning_effort={effort}",
               "-o", os.path.abspath(base) + ".last.txt", "-"]
        log = open(base + ".log.txt", "w", encoding="utf-8")
        procs.append((p, subprocess.Popen(cmd, stdin=open(p, "rb"), stdout=log, stderr=subprocess.STDOUT), log))
    bad = 0
    for p, pr, log in procs:
        rc = pr.wait()
        log.close()
        bad += rc != 0
        print(f"{'ok ' if rc == 0 else 'ERR'} exit={rc} {p}")
    print(f"codex: {len(procs) - bad}/{len(procs)} ok")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Opus + Codex dual judging of review findings, negotiated to agreement")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("cache")
        p.add_argument("--dir", help="review root (default <cache dir>/review)")
        p.add_argument("--run", help="the review run's subdirectory")
        p.add_argument("groups", nargs="+", metavar="GROUP")

    common(sub.add_parser("judge-pack", help="challenge_G.jsonl -> dual/judge_G.md for Codex"))
    m = sub.add_parser("merge", help="Opus vs Codex verdicts -> dual/state_G.json (agreed / open)")
    common(m)
    m.add_argument("--proposer", choices=["codex"], help="the findings are Codex's own: count them as Codex's accept")
    for name in ("neg-pack", "neg-collect"):
        p = sub.add_parser(name, help="negotiation round: write the open items for a side / read its answers")
        common(p)
        p.add_argument("--side", choices=SIDES, required=True)
    f = sub.add_parser("finish", help="-> verdicts_G.dual.jsonl (read by `review final`)")
    common(f)
    f.add_argument("--max-rounds", type=int, default=MAX_ROUNDS)
    f.add_argument("--force", action="store_true", help="tie-break what is still open before the round limit")
    for name in ("read-pack", "read-collect"):
        p = sub.add_parser(name, help="Codex reads the final text on its own: write its parts / import its findings")
        p.add_argument("cache")
        p.add_argument("--dir", help="review root (default <cache dir>/review)")
        p.add_argument("--run", help="the review run's subdirectory")
        p.add_argument("--group", default="cx", help="name of the resulting findings group (default cx)")
        if name == "read-pack":
            p.add_argument("--size", type=int, default=200, help="segments per part (default 200)")
            p.add_argument("--range", metavar="A-B", help="only text_index A..B")
    rc = sub.add_parser("run-codex", help="run codex exec on prompt files in parallel")
    rc.add_argument("prompts", nargs="+")
    rc.add_argument("--codex", help="codex binary (default $CODEX_BIN or ~/.local/bin/codex)")
    rc.add_argument("--model", help="model id (default: whatever codex itself is configured to use); "
                                    "use the current flagship -- look it up, this tool does not know it")
    rc.add_argument("--effort", default="high", help="model_reasoning_effort (default high)")
    a = ap.parse_args(argv)
    if a.cmd == "run-codex":
        return run_codex(a.prompts, a.codex, model=a.model, effort=a.effort)
    if getattr(a, "dir", None) == "" or getattr(a, "run", None) == "":
        ap.error("--dir / --run is empty (an unset shell variable?)")
    paths = Paths(a.cache, a.dir, a.run)
    if a.cmd == "read-pack":
        try:
            rng = parse_range(a.range)
        except ValueError as e:
            ap.error(str(e))
        read_pack(paths, a.group, a.size, rng)
    elif a.cmd == "read-collect":
        read_collect(paths, a.group)
    elif a.cmd == "judge-pack":
        judge_pack(paths, a.groups)
    elif a.cmd == "merge":
        t = merge(paths, a.groups, a.proposer)
        print(json.dumps(t))
        return 1 if t["missing"] else 0
    elif a.cmd == "neg-pack":
        neg_pack(paths, a.groups, a.side)
    elif a.cmd == "neg-collect":
        print(json.dumps(neg_collect(paths, a.groups, a.side)))
    elif a.cmd == "finish":
        print(json.dumps(finish(paths, a.groups, a.max_rounds, a.force)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

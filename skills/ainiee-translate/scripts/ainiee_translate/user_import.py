"""Import a translation the user already made (a plain txt/md of the whole book) into a parsed project.

Validated on ENT "The Good That Men Do" (2026-12): sentence-level mechanical alignment drifts and
cross-wires paragraphs, so it is not used. Instead:

  align  cache + user txt -> chapter-matched, line-level DP draft per segment, cut into worker groups
         (<dir>/groups/gN.json, gN_zh.txt, gN.md -- or gN.1.md, gN.2.md… when over the Read tool's size;
         groups.json lists them), heading/TOC segments filled directly (auto.json),
         problems.json (chapters with no counterpart), BRIEF.md
  check  a worker's groups/out_gN.jsonl: every translation is a verbatim piece of the user's text,
         every user line is used, <i>/<b>/⟦n⟧ counts match the source -> exit 1 on errors
  merge  every group (re-checked) + auto.jsonl -> final.jsonl for `batch write`, missing.json

Workers (Sonnet `ainiee-translate:worker`, dispatched by references/import_workflow.js) only move the
user's words onto the right English segment and add the source's <i>/<b>; the draft is a hint
that is often off by a paragraph. Segments the user never translated are marked missing.
"""
import argparse
import glob
import json
import math
import os
import re
import shlex
import sys

from . import cache_io
from .batch import chapters

WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
EN_NAMED = {"prologue": "prologue", "epilogue": "epilogue", "historian's note": "historians_note",
            "historians note": "historians_note", "interlude": "interlude", "afterword": "afterword",
            "acknowledgments": "acknowledgments", "acknowledgements": "acknowledgments",
            "about the author": "about_author", "about the authors": "about_author",
            "contents": "contents", "table of contents": "contents"}
ZH_NAMED = {"序章": "prologue", "序幕": "prologue", "楔子": "prologue", "序言": "prologue", "尾声": "epilogue",
            "历史学家注": "historians_note", "历史学家按": "historians_note", "史学家注": "historians_note",
            "插曲": "interlude", "幕间": "interlude", "后记": "afterword", "致谢": "acknowledgments",
            "关于作者": "about_author", "作者简介": "about_author"}
# a contents-page entry whose heading the user's text lacks
ZH_DEFAULT = {"contents": "目录", "prologue": "序章", "epilogue": "尾声", "historians_note": "历史学家注",
              "interlude": "插曲", "afterword": "后记", "acknowledgments": "致谢", "about_author": "关于作者"}
CN = "零一二三四五六七八九"
HR = re.compile(r"\s*(?:[-*_=—]\s*){3,}")


def plain(s: str) -> str:
    return re.sub(r"<[^>]+>|⟦/?\d+⟧", "", s or "")


def _en_num(w: str) -> int | None:
    w = w.lower().replace("–", "-")
    if w.isdigit():
        return int(w)
    if w in WORDS:
        return WORDS.index(w) + 1
    t, _, o = w.partition("-")
    if t in TENS and (not o or o in WORDS[:9]):
        return TENS[t] + (WORDS.index(o) + 1 if o else 0)
    return None


def en_key(text: str):
    """('ch', n) / ('part', n) / named key for a source heading segment, else None (whole line only)."""
    s = re.sub(r"\s+", " ", plain(text)).strip().strip(".").replace("’", "'")
    m = re.fullmatch(r"(chapter|part|book)\s+([\w\-–]+)", s, re.I)
    if m and _en_num(m.group(2)):
        return ("part" if m.group(1).lower() in ("part", "book") else "ch", _en_num(m.group(2)))
    if re.fullmatch(r"\d{1,3}", s):
        return ("ch", int(s))
    return EN_NAMED.get(s.lower())


def _cn_num(s: str) -> int | None:
    if s.isdigit():
        return int(s)
    s = s.replace("〇", "零").replace("两", "二")
    if not s or any(c not in CN + "十百" for c in s):
        return None
    n, cur = 0, 0
    for c in s:
        if c == "百":
            n += (cur or 1) * 100; cur = 0
        elif c == "十":
            n += (cur or 1) * 10; cur = 0
        else:
            cur = CN.index(c)
    return n + cur


def cnum(n: int) -> str:
    if n < 10:
        return CN[n]
    if n < 100:
        t, o = divmod(n, 10)
        return ("" if t == 1 else CN[t]) + "十" + ("" if o == 0 else CN[o])
    return str(n)


def zh_key(line: str):
    """Key of a chapter heading line in the user's text (第六章 / 第六章 归来 / 6 / Chapter 6 / 序章 …)."""
    s = re.sub(r"^#+\s*|[*_]", "", line).strip()
    m = re.fullmatch(r"第\s*([0-9零〇一二两三四五六七八九十百]+)\s*([章部卷])(?:[\s:：、.·—-].*)?", s)
    if m and _cn_num(m.group(1)):
        return ("part" if m.group(2) in "部卷" else "ch", _cn_num(m.group(1)))
    if re.fullmatch(r"\d{1,3}", s):
        return ("ch", int(s))
    return ZH_NAMED.get(s) or en_key(s)


def _label(k) -> str:
    return f"{k[0]} {k[1]}" if isinstance(k, tuple) else k


def zh_chunks(path: str) -> tuple[dict, list[str]]:
    """{key: {"head": heading line, "lines": [...]}}; a key seen twice (a contents page lists every
    heading) keeps the occurrence with the most text."""
    with open(path, encoding="utf-8-sig") as f:
        raw = f.read().replace("\r", "").split("\n")
    got, cur, notes = [], {"key": "front", "head": None, "lines": []}, []
    got.append(cur)
    for l in raw:
        s = l.strip()
        if not s or HR.fullmatch(s):
            continue
        k = zh_key(s)
        if k:
            cur = {"key": k, "head": s, "lines": []}
            got.append(cur)
        else:
            cur["lines"].append(s)
    best = {}
    for c in got:
        n = sum(map(len, c["lines"]))
        if c["key"] in best and n <= sum(map(len, best[c["key"]]["lines"])):
            continue
        best[c["key"]] = c
    dup = [c["key"] for c in got if best[c["key"]] is not c and c["key"] != "front"]
    if dup:
        notes.append(f"headings seen more than once (contents page?): kept the longest of {sorted(set(map(_label, dup)))}")
    return best, notes


def zh_heading(k, head: str) -> str:
    s = re.sub(r"^#+\s*|[*_]", "", head).strip()
    if isinstance(k, tuple) and k[0] == "ch" and not s.startswith("第"):
        return f"第{cnum(k[1])}章"
    if isinstance(k, tuple) and k[0] == "part" and not s.startswith("第"):
        return f"第{cnum(k[1])}部"
    return s


def dp_align(E: list[dict], Z: list[str]) -> tuple[dict, list[dict]]:
    """Line-level DP (ENT import): each source segment takes 0..12 consecutive user lines, or 2-3
    segments share one line. Cost = squared log length ratio against the chapter's own zh/en ratio.
    -> ({text_index: draft}, [unresolved many-to-one spans], {text_index: user lines placed there, in order,
    every line exactly once})."""
    L = lambda s: max(len(s), 1)
    el = [L(plain(e["source_text"])) for e in E]
    zl = [L(z) for z in Z]
    r = sum(zl) / max(sum(el), 1)
    n, m, INF = len(E), len(Z), float("inf")
    D = [[INF] * (m + 1) for _ in range(n + 1)]
    B = [[None] * (m + 1) for _ in range(n + 1)]
    D[0][0] = 0.0

    def cost(a, b):
        if a == 0 or b == 0:
            return 12 + 0.01 * (a + b)
        x = math.log((b + 20) / (a * r + 20))
        return x * x * 20

    moves = [(1, k) for k in range(0, 13)] + [(0, 1), (2, 1), (3, 1)]
    for i in range(n + 1):
        for j in range(m + 1):
            if D[i][j] == INF:
                continue
            for a, b in moves:
                if i + a > n or j + b > m:
                    continue
                pen = 0 if a == 1 and b >= 1 else (1.5 if a and b else 0)
                c = D[i][j] + cost(sum(el[i:i + a]), sum(zl[j:j + b])) + pen
                if c < D[i + a][j + b]:
                    D[i + a][j + b], B[i + a][j + b] = c, (a, b)
    path, i, j = [], n, m
    while i or j:
        a, b = B[i][j]
        path.append((i - a, i, j - b, j))
        i, j = i - a, j - b
    drafts, prob, place = {}, [], {e["text_index"]: [] for e in E}
    for i0, i1, j0, j1 in reversed(path):
        es, zs = E[i0:i1], Z[j0:j1]
        anchor = E[i1 - 1] if i1 > i0 else E[max(i0 - 1, 0)]   # lines no segment took sit with the previous one
        place[anchor["text_index"]] += zs
        if len(es) == 1 and zs:
            short = all(len(z) < 30 and not re.search(r"[。！？…”」]$", z) for z in zs)   # dateline pieces
            drafts[es[0]["text_index"]] = (" " if short else "").join(zs)
        elif len(es) > 1:
            prob.append({"kind": f"{len(es)}-{len(zs)}", "ids": [e["text_index"] for e in es]})
    return drafts, prob, place


def _check_cmd(d: str, g: str) -> str:
    scripts = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return (f"PYTHONPATH={shlex.quote(scripts)} " +
            " ".join(shlex.quote(x) for x in (sys.executable, "-m", "ainiee_translate.user_import", "check", d, g)))


BRIEF = """你把用户已有的中文译文逐段搬进对应的英文段。只搬运，不改写。

输入在下方「待处理段与用户原文」（可能分成几个文件，按顺序接着读）：每段 `### 段号`、`EN:` 英文；其下的 `ZH?` 行是用户原文，**按原顺序每行出现一次**，机器把它放在大致对应的段下（常错位一两段、常把两段的译文放在同一段下，只作参考）。`=== ` 行是章节分隔，不是正文。
输出写到 `{out}`，每段一行 `{{"text_index": 123, "translated_text": "……"}}`；用户原文里确实没有这段的译文时写 `{{"text_index": 123, "missing": true}}`。用一次 Write 写完。

规则：
- 译文必须是用户原文的原样片段：可以把一行拆给几段，也可以把几行短行（日期、地点行）合给一段；不改字、不润色、不纠错、不补译，空格随意。用户原文的每一行都要用上。
- 按英文的 `<i>…</i>` / `<b>…</b>` 在中文对应的词句上加同样的标记，个数相同；整段斜体就整段包。英文里的 `⟦n⟧` 占位符原样各留一次。
- 用户原文里的 markdown 星号可以去掉。

写完跑检查，按报错用 Edit 只改那几行，再跑，直到输出 OK：
```
{check}
```

返回：missing 的 text_index 列表；另有拿不准的对应关系各一行（text_index + 一句话）。
"""


def align(cache_path: str, txt: str, out_dir: str, target: int = 160) -> dict:
    proj = cache_io.load_cache(cache_path)
    zh, notes = zh_chunks(txt)
    runs = [(k, [it for it in items if it.translation_status == 0 and (it.source_text or "").strip()])
            for k, items in chapters(proj)]
    seg = lambda it: {"text_index": it.text_index, "source_text": it.source_text}
    auto, prob, chunks = [], [], []          # chunks: [key, heading item | None, [body items]]
    for rk, items in runs:
        if not items:
            continue
        keys = [en_key(it.source_text) for it in items]
        if rk == "ncx" or plain(items[0].source_text).strip().lower() in ("contents", "table of contents") \
                or (len(items) >= 3 and sum(k is not None for k in keys) * 2 >= len(items)):
            for it, k in zip(items, keys):              # contents page / ncx: headings only
                head = zh_heading(k, zh[k]["head"]) if k in zh and zh[k]["head"] else \
                    (zh_heading(k, "") if isinstance(k, tuple) else ZH_DEFAULT.get(k))
                if head:
                    p = plain(it.source_text).strip()
                    auto.append({"text_index": it.text_index, "translated_text": it.source_text.replace(p, head)})
                else:
                    prob.append({"kind": "toc", "ids": [it.text_index], "en": [it.source_text]})
            continue
        if keys[0]:
            chunks.append([keys[0], items[0], items[1:]])
        elif not chunks:
            chunks.append(["front", None, items])
        else:
            chunks[-1][2].extend(items)                   # a chapter split over several spine files
    groups, cur, n, used = [], [], 0, set()
    for k, head, body in chunks:
        z = zh.get(k)
        if z is None or (not z["lines"] and body):
            ids = ([head.text_index] if head else []) + [it.text_index for it in body]
            prob.append({"kind": "nozh", "chapter": _label(k), "ids": ids})
            continue
        used.add(k)
        if head is not None:
            p = plain(head.source_text).strip()
            auto.append({"text_index": head.text_index,
                         "translated_text": head.source_text.replace(p, zh_heading(k, z["head"]))})
        if not body:
            continue
        E = [seg(it) for it in body]
        drafts, pr, place = dp_align(E, z["lines"])
        prob += [dict(x, chapter=_label(k)) for x in pr]
        rows = [dict(e, draft=drafts.get(e["text_index"], ""), _near=place[e["text_index"]]) for e in E]
        if n and n + len(rows) > target:              # lazy: a chapter longer than target stays one group
            groups.append(cur); cur, n = [], 0
        cur.append((k, rows, z["lines"])); n += len(rows)
    if cur:
        groups.append(cur)
    for k, z in zh.items():
        if k not in used and z["lines"] and not (k == "front" and sum(map(len, z["lines"])) < 200):
            prob.append({"kind": "unused_zh", "chapter": _label(k), "lines": len(z["lines"]), "head": z["head"]})
    gd = os.path.join(out_dir, "groups")
    os.makedirs(gd, exist_ok=True)
    for f in glob.glob(os.path.join(gd, "g*.*")):
        os.remove(f)
    index = []
    from .review import PART_TOKENS, _tokens
    for gi, g in enumerate(groups, 1):
        gid = f"g{gi}"
        segs = [{k: v for k, v in r.items() if k != "_near"} for _, rows, _ in g for r in rows]
        zh_txt = "".join(f"=== {_label(k)}\n" + "".join(l + "\n" for l in lines) for k, _, lines in g)
        with open(os.path.join(gd, f"{gid}.json"), "w", encoding="utf-8") as f:
            json.dump(segs, f, ensure_ascii=False, indent=0)
        with open(os.path.join(gd, f"{gid}_zh.txt"), "w", encoding="utf-8") as f:
            f.write(zh_txt)
        brief = BRIEF.format(out=os.path.join(gd, f"out_{gid}.jsonl"), check=_check_cmd(out_dir, gid))
        blocks = []
        for k, rows, _ in g:
            blocks.append(f"=== {_label(k)}\n")
            for r in rows:
                blocks.append(f"### {r['text_index']}\nEN: {r['source_text']}\n"
                              + "".join(f"ZH? {l}\n" for l in r["_near"]) + "\n")
        parts, cur = [], f"# 导入用户译稿 — {gid}（{len(segs)} 段）\n\n{brief}\n## 待处理段与用户原文\n\n"
        for blk in blocks:      # the Read tool returns at most ~25k tokens per call
            if _tokens(cur) + _tokens(blk) > PART_TOKENS and "\n### " in cur:
                parts.append(cur); cur = f"# 导入用户译稿 — {gid}（续）\n\n"
            cur += blk
        parts.append(cur)
        files = [os.path.join(gd, f"{gid}.md")] if len(parts) == 1 else \
            [os.path.join(gd, f"{gid}.{n}.md") for n in range(1, len(parts) + 1)]
        for fp, txt in zip(files, parts):
            with open(fp, "w", encoding="utf-8") as f:
                f.write(txt)
        index.append({"group": gid, "segments": len(segs), "chapters": [_label(k) for k, _, _ in g], "files": files})
    with open(os.path.join(out_dir, "BRIEF.md"), "w", encoding="utf-8") as f:
        f.write(BRIEF.format(out="groups/out_<G>.jsonl", check=_check_cmd(out_dir, "<G>")))
    for name, obj in (("auto.json", auto), ("problems.json", prob), ("groups.json", index)):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    rep = {"groups": len(index), "segments": sum(x["segments"] for x in index), "auto": len(auto),
           "problems": {k: sum(1 for p in prob if p["kind"] == k) for k in sorted({p["kind"] for p in prob})},
           "nozh_segments": sum(len(p["ids"]) for p in prob if p["kind"] == "nozh"), "notes": notes}
    print(json.dumps(rep, ensure_ascii=False))
    return rep


def _norm(s: str) -> str:
    return re.sub(r"\s+|<[^>]+>|⟦/?\d+⟧|\*", "", s or "")


def check(out_dir: str, g: str, quiet: bool = False) -> list[str]:
    gd = os.path.join(out_dir, "groups")
    with open(os.path.join(gd, f"{g}.json"), encoding="utf-8") as f:
        segs = json.load(f)
    with open(os.path.join(gd, f"{g}_zh.txt"), encoding="utf-8") as f:
        lines = [l for l in f.read().split("\n") if l.strip() and not l.startswith("=== ")]
    pool = "".join(_norm(l) for l in lines)
    errs, out = [], {}
    op = os.path.join(gd, f"out_{g}.jsonl")
    if not os.path.exists(op):
        errs.append(f"no {op}")
    else:
        for n, l in enumerate(open(op, encoding="utf-8"), 1):
            if not l.strip():
                continue
            try:
                o = json.loads(l)
                i = int(o["text_index"])
            except (ValueError, KeyError, TypeError):
                errs.append(f"line {n}: not a JSON object with text_index"); continue
            if i in out:
                errs.append(f"{i}: duplicate")
            out[i] = o
    ids = {s["text_index"] for s in segs}
    used = []
    for s in segs:
        i, o = s["text_index"], out.get(s["text_index"])
        if not o:
            if out:
                errs.append(f"{i}: no output line")
            continue
        if o.get("missing") is True:
            continue
        t = o.get("translated_text")
        if not isinstance(t, str) or not t.strip():
            errs.append(f'{i}: empty text (write "missing": true when the user text has no translation)'); continue
        for tag in ("<i>", "</i>", "<b>", "</b>"):
            if t.count(tag) != s["source_text"].count(tag):
                errs.append(f"{i}: {tag} count {t.count(tag)} != source {s['source_text'].count(tag)}")
        for tok in sorted(set(re.findall(r"⟦/?\d+⟧", s["source_text"]))):
            if t.count(tok) != s["source_text"].count(tok):
                errs.append(f"{i}: placeholder {tok} count differs from the source")
        if _norm(t) not in pool:
            errs.append(f"{i}: not a verbatim piece of the user's text (spaces/tags/* ignored): {t[:40]}")
        used.append(_norm(t))
    extra = sorted(k for k in out if k not in ids)
    if extra:
        errs.append(f"ids not in this group: {extra[:10]}")
    joined = "".join(used)
    errs += [f"user line not used anywhere: {l[:50]}" for l in lines if _norm(l) and _norm(l) not in joined]
    if not quiet:
        miss = [s["text_index"] for s in segs if out.get(s["text_index"], {}).get("missing") is True]
        print("\n".join(errs[:40]) if errs else f"OK {g}: {len(segs)} segs, missing={miss}")
        if len(errs) > 40:
            print(f"... {len(errs) - 40} more")
    return errs


def clean(t: str) -> str:
    """Markdown the user's draft carried (**bold**, *italic*, trailing ---)."""
    t = re.sub(r"\*\*([^*]+)\*\*", r"\1", t)
    t = re.sub(r"(?<![A-Za-z0-9])\*([^*\n]+)\*", r"\1", t)
    return re.sub(r"\s*-{3,}\s*$", "", t).strip()


def merge(out_dir: str, force: bool = False) -> dict:
    with open(os.path.join(out_dir, "groups.json"), encoding="utf-8") as f:
        index = json.load(f)
    bad = [x["group"] for x in index if check(out_dir, x["group"], quiet=True)]
    if bad and not force:
        print(f"groups failing check: {bad} (fix them, or --force to merge the rest)")
        return {"failed": bad}
    rows, missing = [], []
    for x in index:
        g = x["group"]
        if g in bad:
            continue
        for l in open(os.path.join(out_dir, "groups", f"out_{g}.jsonl"), encoding="utf-8"):
            if not l.strip():
                continue
            o = json.loads(l)
            if o.get("missing") is True:
                missing.append(int(o["text_index"]))
            else:
                rows.append({"text_index": int(o["text_index"]), "translated_text": clean(o["translated_text"])})
    with open(os.path.join(out_dir, "auto.json"), encoding="utf-8") as f:
        rows += json.load(f)
    with open(os.path.join(out_dir, "problems.json"), encoding="utf-8") as f:
        missing += [i for p in json.load(f) if p["kind"] in ("nozh", "toc") for i in p["ids"]]
    for g in bad:
        with open(os.path.join(out_dir, "groups", f"{g}.json"), encoding="utf-8") as f:
            missing += [s["text_index"] for s in json.load(f)]
    rows.sort(key=lambda r: r["text_index"])
    with open(os.path.join(out_dir, "final.jsonl"), "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    with open(os.path.join(out_dir, "missing.json"), "w") as f:
        json.dump(sorted(set(missing)), f)
    rep = {"write": len(rows), "missing": len(set(missing)), "skipped_groups": bad,
           "stars_left": sum("*" in r["translated_text"] for r in rows)}
    print(json.dumps(rep, ensure_ascii=False))
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description="Import the user's own translation (txt/md) into a parsed project")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("align", help="chapter-matched DP draft, cut into worker groups")
    a1.add_argument("cache")
    a1.add_argument("txt")
    a1.add_argument("--out-dir", required=True)
    a1.add_argument("--target", type=int, default=160, help="segments per worker group (whole chapters)")
    c = sub.add_parser("check", help="lint a worker's out_gN.jsonl; exit 1 on errors")
    c.add_argument("dir")
    c.add_argument("group")
    m = sub.add_parser("merge", help="all groups + headings -> final.jsonl + missing.json")
    m.add_argument("dir")
    m.add_argument("--force", action="store_true", help="merge despite failing groups (their segments go to missing)")
    a = ap.parse_args(argv)
    if a.cmd == "align":
        align(a.cache, a.txt, a.out_dir, a.target)
    elif a.cmd == "check":
        return 1 if check(a.dir, a.group) else 0
    elif a.cmd == "merge":
        return 1 if merge(a.dir, a.force).get("failed") else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

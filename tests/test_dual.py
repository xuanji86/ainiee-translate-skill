import json
import os
import re

import pytest

from ainiee_translate import batch, dual, review


def _setup(tmp_path, make_project, findings, opus, codex=None):
    """cache 1 "一 二 三" / 2 "四 <i>五</i> 六" / 3 "七" in group g1; findings gated and sent to the Challenger."""
    from ainiee_translate import cache_io
    proj = make_project(sources=["one two three", "four <i>five</i> six", "seven"], project_id="t")
    cache_io.set_translation(proj, 1, "一 二 三")
    cache_io.set_polish(proj, 2, "四 <i>五</i> 六")
    cache_io.set_translation(proj, 3, "七")
    cache = tmp_path / "work" / "cache.json"
    cache.parent.mkdir()
    cache_io.save_cache(proj, str(cache))
    cache = str(cache)
    paths = review.Paths(cache)
    os.makedirs(paths.groups)
    batch.main(["split", cache, "--stage", "review", "--prefix", "g", "--target", "10", "--out-dir", paths.groups,
                "--context", "0"])
    rules = review.load_rules(paths)
    review.write_jsonl(paths.f("findings_g1.jsonl"), findings)
    review.pre(paths, rules, [paths.f("findings_g1.jsonl")])
    review.segs_for(paths, [paths.f("findings_g1.pre.jsonl")], mode="slim")
    review.write_jsonl(paths.f("verdicts_g1.jsonl"), opus)
    if codex is not None:
        review.write_jsonl(paths.f("verdicts_g1.codex.jsonl"), codex)
    return cache, paths, rules


def _fd(n, ti, off, prop, cat="B"):
    return {"id": f"g1-00{n}", "text_index": ti, "category": cat, "severity": 2, "offending": off, "proposed": prop}


def _v(n, verdict, amended=None):
    return {"id": f"g1-00{n}", "verdict": verdict, "reason": "r", **({"amended": amended} if amended else {})}


FINDINGS = [_fd(1, 1, "二", "贰"), _fd(2, 1, "三", "叁", cat="C"), _fd(3, 3, "七", "柒", cat="C"), _fd(4, 2, "六", "陆")]


def test_merge_negotiate_finish_and_final_applies_agreed_c(tmp_path, make_project):
    cache, paths, rules = _setup(tmp_path, make_project, FINDINGS,
                                 opus=[_v(1, "accept"), _v(2, "accept"), _v(3, "reject"), _v(4, "amend", "陆陆")],
                                 codex=[_v(1, "accept"), _v(2, "reject"), _v(3, "reject"), _v(4, "amend", "陆 ")])
    t = dual.merge(paths, ["g1"])
    assert (t["agreed"], t["open"], t["missing"]) == (2, 2, 0)          # 001 accept/accept, 003 reject/reject
    md = dual.neg_pack(paths, ["g1"], "codex")
    assert md == [paths.f("dual/neg_codex_r1_g1.md")]
    txt = open(md[0], encoding="utf-8").read()
    assert "Claude Opus" in txt and "{INPUT}" not in txt and paths.f("dual/neg_codex_r1_g1.jsonl") in txt
    rows = json.load(open(paths.f("dual/neg_codex_r1_g1.json"), encoding="utf-8"))
    assert {r["id"] for r in rows} == {"g1-002", "g1-004"} and rows[0]["other"]["verdict"] in ("accept", "amend")
    # Codex agrees on 002 (accept), holds 004 with Opus's own text -> converged
    review.write_jsonl(paths.f("dual/neg_codex_r1_g1.jsonl"), [
        {"id": "g1-002", "stance": "agree", "reason": "ok"},
        {"id": "g1-004", "stance": "hold", "verdict": "amend", "amended": "陆陆", "reason": "fine, same as yours"}])
    t = dual.neg_collect(paths, ["g1"], "codex")
    assert t == {"agreed": 4, "open": 0}
    dual.finish(paths, ["g1"])
    vs = {v["id"]: v for v in review.read_jsonl(paths.f("verdicts_g1.dual.jsonl"))}
    assert {k: v["verdict"] for k, v in vs.items()} == {"g1-001": "accept", "g1-002": "accept", "g1-003": "reject",
                                                       "g1-004": "amend"}
    assert all(v["dual"] for v in vs.values()) and vs["g1-004"]["amended"] == "陆陆"
    res = review.final(paths, rules, ["g1"])[0]
    # the agreed C (002) is applied with the A/B ones, not sent to the human list
    assert (res["apply_segments"], res["review"], res["rejected"]) == (2, 0, 1)
    apply = {r["text_index"]: r["polished_text"] for r in json.load(open(paths.f("apply_g1.json"), encoding="utf-8"))}
    assert apply == {1: "一 贰 叁", 2: "四 <i>五</i> 陆陆"}


def test_collect_reports_missing_and_bad_answers(tmp_path, make_project):
    cache, paths, _ = _setup(tmp_path, make_project, FINDINGS[:2],
                             opus=[_v(1, "accept"), _v(2, "accept")], codex=[_v(1, "reject"), _v(2, "reject")])
    dual.merge(paths, ["g1"])
    dual.neg_pack(paths, ["g1"], "codex")
    review.write_jsonl(paths.f("dual/neg_codex_r1_g1.jsonl"), [
        {"id": "g1-001", "stance": "hold", "verdict": "maybe"}])
    with pytest.raises(SystemExit) as e:
        dual.neg_collect(paths, ["g1"], "codex")
    assert "g1-001: hold needs verdict" in str(e.value) and "g1-002: no answer" in str(e.value)


def test_finish_refuses_open_items_before_the_limit_then_takes_the_smaller_change(tmp_path, make_project):
    cache, paths, _ = _setup(tmp_path, make_project, FINDINGS[:2],
                             opus=[_v(1, "accept"), _v(2, "amend", "叁叁")], codex=[_v(1, "reject"), _v(2, "accept")])
    dual.merge(paths, ["g1"])
    with pytest.raises(SystemExit, match="still open"):
        dual.finish(paths, ["g1"])
    for rnd, side in ((1, "codex"), (2, "opus")):            # both sides hold for two rounds
        dual.neg_pack(paths, ["g1"], side)
        st = dual.load_state(paths, "g1")
        review.write_jsonl(paths.f(f"dual/neg_{side}_r{rnd}_g1.jsonl"), [
            {"id": k, "stance": "hold", "verdict": r["positions"][side]["verdict"],
             "amended": r["positions"][side]["amended"], "reason": "still"} for k, r in st["items"].items()])
        dual.neg_collect(paths, ["g1"], side)
    t = dual.finish(paths, ["g1"], max_rounds=2)
    vs = {v["id"]: v for v in review.read_jsonl(paths.f("verdicts_g1.dual.jsonl"))}
    assert t["tiebreak"] == 2
    assert vs["g1-001"]["verdict"] == "reject" and vs["g1-002"]["verdict"] == "accept"   # reject > accept > amend


def test_codex_findings_count_the_proposer_as_accept(tmp_path, make_project):
    cache, paths, _ = _setup(tmp_path, make_project, FINDINGS[:2], opus=[_v(1, "accept"), _v(2, "reject")])
    t = dual.merge(paths, ["g1"], proposer="codex")
    assert (t["agreed"], t["open"]) == (1, 1)
    st = dual.load_state(paths, "g1")
    assert st["items"]["g1-002"]["positions"]["codex"]["verdict"] == "accept"


def test_judge_pack_writes_prompt_and_merge_flags_missing_judges(tmp_path, make_project):
    cache, paths, _ = _setup(tmp_path, make_project, FINDINGS[:2], opus=[_v(1, "accept")])
    md = dual.judge_pack(paths, ["g1"])
    txt = open(md[0], encoding="utf-8").read()
    assert paths.f("verdicts_g1.codex.jsonl") in txt and "accept / reject / amend" in txt
    rows = json.load(open(paths.f("dual/judge_g1.json"), encoding="utf-8"))
    assert rows[0]["zh"] == "一 二 三" and rows[0]["en"] == "one two three"
    t = dual.merge(paths, ["g1"])
    assert t["missing"] == 2                                  # no Codex verdicts yet; Opus lacks g1-002


def test_run_codex_runs_each_prompt(tmp_path):
    fake = tmp_path / "codex"
    fake.write_text("#!/bin/sh\ncat > /dev/null\nexit 0\n")
    fake.chmod(0o755)
    p = tmp_path / "a.md"
    p.write_text("hi")
    assert dual.run_codex([str(p)], codex=str(fake)) == 0
    assert (tmp_path / "a.log.txt").exists()


FAKE_CODEX = """#!/bin/sh
printf '%s\\n' "$@" > "$(dirname "$0")/args.txt"
cat > /dev/null
"""


def test_run_codex_can_write_the_verdicts_next_to_dual(tmp_path):
    """workspace-write only allows -C and below; judge prompts sit in review/dual/ and answer into review/."""
    fake = tmp_path / "codex"
    fake.write_text(FAKE_CODEX)
    fake.chmod(0o755)
    d = tmp_path / "review" / "cx-1" / "dual"
    d.mkdir(parents=True)
    (d / "judge_g1.md").write_text("hi")
    assert dual.main(["run-codex", str(d / "judge_g1.md"), "--codex", str(fake), "--model", "m-1", "--effort", "xhigh"]) == 0
    args = (tmp_path / "args.txt").read_text().splitlines()
    assert args[args.index("-C") + 1] == str(d.parent)
    assert args[args.index("-m") + 1] == "m-1" and "model_reasoning_effort=xhigh" in args
    other = tmp_path / "x.md"                                   # a prompt outside dual/ keeps its own directory
    other.write_text("hi")
    assert dual.main(["run-codex", str(other), "--codex", str(fake)]) == 0
    args = (tmp_path / "args.txt").read_text().splitlines()
    assert args[args.index("-C") + 1] == str(tmp_path)
    assert "-m" not in args and "model_reasoning_effort=high" in args


def test_codex_reads_the_final_text_then_negotiates(tmp_path, make_project):
    cache, paths, _ = _setup(tmp_path, make_project, [], opus=[])
    dual.main(["read-pack", cache, "--size", "2"])
    md = open(paths.f("dual/read_cx-1.md"), encoding="utf-8").read()
    assert paths.f("dual/read_cx-1.jsonl") in md and '{"end":2,' in md and not re.search(r"\{[A-Z]+\}", md)
    assert "# 2\nEN four <i>five</i> six\nZH 四 <i>五</i> 六\n" in open(paths.f("dual/read_cx-1.txt"), encoding="utf-8").read()
    with pytest.raises(SystemExit, match="already has a read"):
        dual.main(["read-pack", cache])
    review.write_jsonl(paths.f("dual/read_cx-1.jsonl"), [
        {"text_index": 1, "category": "A", "severity": 2, "offending": "二", "source_evidence": "two", "proposed": "两", "reason": "r"},
        {"end": 2, "issues": 1}])
    with pytest.raises(SystemExit, match=r"read_cx-2.jsonl: no file"):       # a part that never ran is not a clean read
        dual.main(["read-collect", cache])
    assert not os.path.exists(paths.f("findings_cx.jsonl"))
    review.write_jsonl(paths.f("dual/read_cx-2.jsonl"), [{"end": 3, "issues": 0}])
    dual.main(["read-collect", cache])
    f = review.read_jsonl(paths.f("findings_cx.jsonl"))
    assert [(x["id"], x["source"], x["source_evidence"]) for x in f] == [("cx-001", "codex", "two")]
    os.makedirs(os.path.join(paths.root, "prompts"))                          # on into the existing Challenger + negotiation
    open(os.path.join(paths.root, "prompts", "challenger.md"), "w").write("{N}")
    assert review.main(["bundle", cache, "cx", "--role", "challenger", "--strict"]) == 0
    review.write_jsonl(paths.f("verdicts_cx.jsonl"), [{"id": "cx-001", "verdict": "accept", "reason": "ok"}])
    assert dual.merge(paths, ["cx"], proposer="codex") == {"agreed": 1, "open": 0, "missing": 0}


def test_final_refuses_a_group_whose_negotiation_never_finished(tmp_path, make_project):
    cache, paths, rules = _setup(tmp_path, make_project, FINDINGS[:2],
                                 opus=[_v(1, "accept"), _v(2, "accept")], codex=[_v(1, "accept"), _v(2, "reject")])
    dual.merge(paths, ["g1"])
    with pytest.raises(SystemExit, match="still open"):
        dual.finish(paths, ["g1"])
    with pytest.raises(SystemExit, match=r"g1.*dual finish"):          # not Opus's verdicts on their own
        review.final(paths, rules, ["g1"])
    assert not os.path.exists(paths.f("apply_g1.json"))
    dual.finish(paths, ["g1"], force=True)
    assert review.final(paths, rules, ["g1"])[0]["apply_segments"] == 1

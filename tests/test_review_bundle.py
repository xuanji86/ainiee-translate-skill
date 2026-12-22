"""review bundle (v1.22): one read-once file set per Reviewer / Challenger; the mechanical steps the
Haiku agents used to run (hints + coverage, pre + segs) happen inside it; check --verdicts lints a
Challenger's output with the same resolve() as `final`."""
import json
import os

from ainiee_translate import batch, cache_io, review


def _setup(tmp_path, make_project, n=3):
    proj = make_project(sources=["one two three", "four <i>five</i> six", "seven"], project_id="t")
    cache_io.set_translation(proj, 1, "一 二 三")
    cache_io.set_polish(proj, 2, "四 <i>五</i> 六")
    cache_io.set_translation(proj, 3, "七")
    cache = tmp_path / "work" / "cache.json"
    cache.parent.mkdir()
    cache_io.save_cache(proj, str(cache))
    rev = tmp_path / "rev"
    paths = review.Paths(str(cache), str(rev))
    os.makedirs(paths.groups)
    batch.main(["split", str(cache), "--stage", "review", "--prefix", "g", "--target", "10",
                "--out-dir", paths.groups, "--context", "0"])
    os.makedirs(rev / "prompts")
    (rev / "prompts" / "reviewer.md").write_text("审第 {N} 组。", encoding="utf-8")
    (rev / "prompts" / "challenger.md").write_text("否决审第 {N} 组。", encoding="utf-8")
    json.dump({"redline": ["上校"]}, open(rev / "config.json", "w"))
    (cache.parent / "AUTHOR_STYLE.md").write_text("短句成段。", encoding="utf-8")
    return str(cache), paths


def _main(cache, paths, *args):
    return review.main([*args[:1], cache, *args[1:], "--dir", paths.root])


def test_reviewer_bundle_runs_hints_and_coverage_and_inlines_everything(tmp_path, make_project, capsys):
    cache, paths = _setup(tmp_path, make_project)
    review.write_jsonl(paths.f("flags_g1.jsonl"), [
        {"id": "g1-b001", "text_index": 2, "quote": "四", "why": "怪", "severity": 2},
        {"id": "g1-b002", "text_index": 2, "quote": "八", "why": "not in text"}])
    review.write_jsonl(paths.f("read_g1.jsonl"), [
        {"text_index": 2, "kind": "omission", "source_quote": "five", "note": "漏"}, {"end": 3, "issues": 1}])
    assert _main(cache, paths, "bundle", "g1", "--role", "reviewer") == 0
    out = capsys.readouterr().out
    assert "BUNDLE" in out and "WARN" not in out
    # the Haiku steps' outputs exist
    assert json.load(open(paths.f("hints_g1.json")))[0]["flags"][0]["id"] == "g1-b001"
    assert json.load(open(paths.f("pairs_g1.json")))[0]["text_index"] == 2
    assert os.path.exists(paths.f("rules_g1.json"))          # generated when missing
    txt = open(paths.f("bundle_reviewer_g1.md"), encoding="utf-8").read()
    assert "审第 g1 组。" in txt and "{N}" not in txt
    assert "review check" in txt and "--dir" in txt and paths.f("findings_g1.jsonl") in txt
    assert "`上校`" in txt and "短句成段。" in txt and "## A 误译" in txt   # redline, author style, taxonomy
    seg2 = txt[txt.index("### 2"):]
    assert seg2.startswith("### 2\nEN: four <i>five</i> six\nZH: 四 <i>五</i> 六\nFLAG ")
    assert '"g1-b001"' in seg2 and "PAIR " in seg2 and "g1-b002" not in txt
    assert "### 1\n" in txt and "### 3\n" in txt


def test_reviewer_bundle_warns_on_missing_or_broken_ledgers(tmp_path, make_project, capsys):
    cache, paths = _setup(tmp_path, make_project)
    assert _main(cache, paths, "bundle", "g1", "--role", "reviewer") == 0
    out = capsys.readouterr().out
    assert "WARN no Blind Reader flags" in out and "WARN no Pair Reader ledger" in out
    review.write_jsonl(paths.f("read_g1.jsonl"), [{"text_index": 1, "verdict": "ok"}])
    _main(cache, paths, "bundle", "g1", "--role", "reviewer")
    assert "pair-read ledger has errors" in capsys.readouterr().out


def test_bundle_is_cut_into_parts_at_segment_boundaries(tmp_path, make_project, monkeypatch, capsys):
    cache, paths = _setup(tmp_path, make_project)
    monkeypatch.setattr(review, "PART_TOKENS", 1)
    r = review.bundle(paths, "g1", "reviewer")
    assert len(r["bundle"]) == 3 and all(p.endswith(f".{k}.md") for k, p in enumerate(r["bundle"], 1))
    texts = [open(p, encoding="utf-8").read() for p in r["bundle"]]
    assert ["### 1" in texts[0], "### 2" in texts[1], "### 3" in texts[2]] == [True] * 3
    assert "## 任务" in texts[0] and "## 任务" not in texts[1]
    monkeypatch.setattr(review, "PART_TOKENS", 10 ** 6)       # a rerun replaces the stale parts
    r = review.bundle(paths, "g1", "reviewer")
    assert r["bundle"] == [paths.f("bundle_reviewer_g1.md")]
    open(paths.f("bundle_reviewer_g10.md"), "w").close()       # another group's bundle survives
    review.bundle(paths, "g1", "reviewer")
    assert sorted(f for f in os.listdir(paths.dir) if f.startswith("bundle_")) == \
        ["bundle_reviewer_g1.md", "bundle_reviewer_g10.md"]


def test_challenger_bundle_runs_pre_and_slim_segs(tmp_path, make_project, capsys):
    cache, paths = _setup(tmp_path, make_project)
    review.write_jsonl(paths.f("flags_g1.jsonl"), [{"id": "g1-b001", "text_index": 3, "quote": "七", "why": "怪"}])
    review.write_jsonl(paths.f("findings_g1.jsonl"), [
        {"id": "g1-001", "text_index": 1, "category": "A", "severity": 3, "offending": "二", "proposed": "贰",
         "source_evidence": "two", "reason": "r"},
        {"id": "g1-002", "text_index": 3, "category": "C", "severity": 2, "offending": "七", "proposed": "柒",
         "source_evidence": "seven", "reason": "r", "flags": ["g1-b001"]},
        {"id": "g1-003", "text_index": 3, "category": "B", "severity": 2, "offending": "八", "proposed": "捌",
         "reason": "not in text"}])
    review.hints(paths, [paths.f("flags_g1.jsonl")])
    assert _main(cache, paths, "bundle", "g1", "--role", "challenger") == 0
    assert "BUNDLE" in capsys.readouterr().out
    assert [f["id"] for f in review.read_jsonl(paths.f("challenge_g1.jsonl"))] == ["g1-001", "g1-002"]   # flagged C challenged too (v1.23)
    assert review.read_jsonl(paths.f("rejected_g1.jsonl"))[0]["id"] == "g1-003"               # gate ran
    txt = open(paths.f("bundle_challenger_g1.md"), encoding="utf-8").read()
    assert "否决审第 g1 组。" in txt and "--verdicts" in txt and paths.f("verdicts_g1.jsonl") in txt
    assert "### 1\nEN: one two three\nZH: 一 二 三\nFINDING " in txt and "g1-002" in txt
    assert "_new_text" not in txt


def test_challenger_bundle_with_nothing_to_challenge(tmp_path, make_project, capsys):
    cache, paths = _setup(tmp_path, make_project)
    review.write_jsonl(paths.f("findings_g1.jsonl"), [
        {"id": "g1-001", "text_index": 3, "category": "B", "severity": 2, "offending": "八", "proposed": "捌", "reason": "r"}])
    assert _main(cache, paths, "bundle", "g1", "--role", "challenger") == 0
    assert "NOTHING_TO_CHALLENGE" in capsys.readouterr().out
    assert not [f for f in os.listdir(paths.dir) if f.startswith("bundle_")]


def test_check_verdicts(tmp_path, make_project, capsys):
    cache, paths = _setup(tmp_path, make_project)
    review.write_jsonl(paths.f("findings_g1.jsonl"), [
        {"id": f"g1-00{k}", "text_index": 1, "category": "B", "severity": 2, "offending": o, "proposed": p, "reason": "r"}
        for k, (o, p) in enumerate([("一", "壹"), ("二", "贰"), ("三", "叁"), ("一 二", "一二")], 1)])
    _main(cache, paths, "bundle", "g1", "--role", "challenger")
    review.write_jsonl(paths.f("verdicts_g1.jsonl"), [
        {"id": "g1-001", "verdict": "accept", "reason": "ok"},
        {"id": "g1-001", "verdict": "reject", "reason": "dup"},
        {"id": "g1-002", "verdict": "rejected", "reason": "bad value"},
        {"id": "g1-003", "verdict": "amend", "amended": "叁 上校", "reason": "adds a redline word"},
        {"id": "g1-009", "verdict": "accept"}])
    capsys.readouterr()
    assert _main(cache, paths, "check", "g1", "--verdicts") == 1
    out = capsys.readouterr().out
    for s in ("g1-001: duplicate verdict", "g1-002: bad_verdict:rejected", "g1-003: amend_failed:E_redline",
              "'g1-009' is not in challenge_g1.jsonl", "without a verdict: ['g1-004']"):
        assert s in out, s
    review.write_jsonl(paths.f("verdicts_g1.jsonl"), [
        {"id": "g1-001", "verdict": "accept", "reason": "ok"}, {"id": "g1-002", "verdict": "Reject ", "reason": "x"},
        {"id": "g1-003", "verdict": "amend", "amended": "叄", "reason": "glyph"},
        {"id": "g1-004", "verdict": "accept", "category": "C", "severity": 1, "reason": "c"}])
    assert _main(cache, paths, "check", "g1", "--verdicts") == 0
    assert capsys.readouterr().out.startswith("OK")


def test_check_says_what_tripped_the_gate(tmp_path, make_project, capsys):
    cache, paths = _setup(tmp_path, make_project)
    json.dump({"redline": ["上校"], "settled": ["六"]}, open(paths.f("config.json"), "w"))
    review.write_jsonl(paths.f("findings_g1.jsonl"), [
        {"id": "g1-001", "text_index": 2, "category": "B", "severity": 2, "offending": "<i>五</i> 六",
         "proposed": "<i>五</i>", "reason": "r"},
        {"id": "g1-002", "text_index": 1, "category": "B", "severity": 2, "offending": "一 二", "proposed": "One 二",
         "reason": "r"},
        {"id": "g1-003", "text_index": 1, "category": "B", "severity": 2, "offending": "九", "proposed": "玖", "reason": "r"}])
    assert _main(cache, paths, "check", "g1") == 1
    out = capsys.readouterr().out
    assert "g1-001: gate E_settled_removed: drops settled ['六']" in out
    assert "g1-002: gate name_touch: Latin tokens differ (removed [], added ['One'])" in out and "latin_change" in out
    assert "g1-003: gate ambiguous(0): offending is not in this segment's ZH" in out


def test_strict_bundle_and_artifacts_go_by_the_files(tmp_path, make_project, capsys):
    """Homecoming: two groups never got a pair-read file and the workflow still reported them done."""
    cache, paths = _setup(tmp_path, make_project)

    def run(*args):
        capsys.readouterr()
        rc = _main(cache, paths, *args)
        return rc, capsys.readouterr().out

    rc, out = run("bundle", "g1", "--role", "reviewer", "--strict")
    assert rc == 1 and out.startswith("MISSING blind pair") and not [f for f in os.listdir(paths.dir) if f.startswith("bundle_")]
    review.write_jsonl(paths.f("flags_g1.jsonl"), [])
    review.write_jsonl(paths.f("read_g1.jsonl"), [{"text_index": 1, "kind": "omission", "source_quote": "two", "note": "漏"}])
    assert run("bundle", "g1", "--role", "reviewer", "--strict")[1].startswith("MISSING pair")      # written, but not finished
    review.write_jsonl(paths.f("read_g1.jsonl"), [{"end": 3, "issues": 0}])
    assert run("bundle", "g1", "--role", "reviewer", "--strict")[0] == 0
    assert run("bundle", "g1", "--role", "challenger", "--strict")[1].startswith("MISSING reviewer")
    rc, out = run("artifacts", "g1", "D")
    assert rc == 1 and "[g1] MISSING reviewer" in out and "[D] MISSING consistency" in out
    review.write_jsonl(paths.f("findings_g1.jsonl"), [
        {"id": "g1-001", "text_index": 1, "category": "B", "severity": 2, "offending": "二", "proposed": "贰", "reason": "r"}])
    review.write_jsonl(paths.f("findings_D.jsonl"), [])
    assert "[g1] MISSING challenger" in run("artifacts", "g1", "D")[1]
    run("bundle", "g1", "--role", "challenger", "--strict")
    review.write_jsonl(paths.f("verdicts_g1.jsonl"), [])
    assert "[g1] MISSING challenger" in run("artifacts", "g1")[1]                                    # a verdict is owed
    review.write_jsonl(paths.f("verdicts_g1.jsonl"), [{"id": "g1-001", "verdict": "accept", "reason": "ok"}])
    assert run("artifacts", "g1", "D") == (0, "[g1] OK\n[D] OK\n")


def test_hints_drops_severity_1(tmp_path, make_project):
    cache, paths = _setup(tmp_path, make_project)
    review.write_jsonl(paths.f("flags_g1.jsonl"), [
        {"id": "g1-b001", "text_index": 1, "quote": "一", "why": "可改可不改", "severity": 1},
        {"id": "g1-b002", "text_index": 1, "quote": "二", "why": "别扭", "severity": 2}])
    review.hints(paths, [paths.f("flags_g1.jsonl")])
    assert [f["id"] for f in json.load(open(paths.f("hints_g1.json")))[0]["flags"]] == ["g1-b002"]
    assert review.read_jsonl(paths.f("rejected_flags_g1.jsonl"))[0]["_reject"] == "severity_1"

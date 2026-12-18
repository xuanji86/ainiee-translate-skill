"""Importing the user's own translation (ENT pilot method, generalised)."""
import json
import os

from ainiee_translate import cache_io, user_import as ui
from ainiee_translate._vendor.ModuleFolders.Service.Cache.CacheFile import CacheFile
from ainiee_translate._vendor.ModuleFolders.Service.Cache.CacheItem import CacheItem
from ainiee_translate._vendor.ModuleFolders.Service.Cache.CacheProject import CacheProject

SPINE = [
    ("toc", ["Contents", "Chapter One", "Chapter Two", "Acknowledgments"]),
    ("c1", ["Chapter One", "<b>Monday, 2155 Earth</b>", "Archer walked in. He sat down at once.",
            "T’Pol raised an eyebrow, which was rare."]),
    ("c1b", ["Trip laughed."]),                                   # same chapter, next spine file
    ("c2", ["Chapter Two", "The <i>Kir’Shara</i> was gone."]),
    ("c9", ["Chapter Nine", "Nobody translated this."]),
]
USER = """人之善行
第一章
第二章
第一章
2155年 星期一
地球
Archer 走了进来。他立刻坐下了。
T’Pol 扬起一侧眉毛，这很少见。
**Trip** 笑了。
---
第二章
Kir’Shara 不见了。
"""


def _setup(tmp_path):
    f = CacheFile(storage_path="book.epub")
    n = 0
    for iid, srcs in SPINE:
        for s in srcs:
            n += 1
            f.items.append(CacheItem(text_index=n, source_text=s, extra={"item_id": iid}))
    cache = tmp_path / "cache.json"
    cache_io.save_cache(CacheProject(files={"book.epub": f}, project_id="t"), str(cache))
    txt = tmp_path / "user.txt"
    txt.write_text(USER, encoding="utf-8")
    out = tmp_path / "import"
    ui.align(str(cache), str(txt), str(out), target=3)
    return str(cache), str(out)


def _j(p):
    return json.load(open(p, encoding="utf-8"))


def test_keys_and_numbers():
    assert ui.en_key("Chapter Twenty-Three") == ("ch", 23) and ui.en_key("<b>12</b>") == ("ch", 12)
    assert ui.en_key("Historian’s Note") == "historians_note" and ui.en_key("Chapter Six: Home") is None
    assert ui.zh_key("第二十三章") == ("ch", 23) and ui.zh_key("## 第一百零五章 归来") == ("ch", 105)
    assert ui.zh_key("序幕") == "prologue" and ui.zh_key("第一章就这样开始了。") is None
    assert [ui.cnum(x) for x in (6, 10, 16, 40, 52)] == ["六", "十", "十六", "四十", "五十二"]


def test_align_matches_chapters_fills_headings_and_groups(tmp_path):
    cache, out = _setup(tmp_path)
    auto = {r["text_index"]: r["translated_text"] for r in _j(os.path.join(out, "auto.json"))}
    assert auto == {1: "目录", 2: "第一章", 3: "第二章", 4: "致谢", 5: "第一章", 10: "第二章"}   # toc defaults; headings
    prob = _j(os.path.join(out, "problems.json"))
    assert any(p["kind"] == "nozh" and p["ids"] == [12, 13] for p in prob)      # chapter nine: no user text
    groups = _j(os.path.join(out, "groups.json"))
    assert [g["chapters"] for g in groups] == [["ch 1"], ["ch 2"]]              # whole chapters, contents page kept out
    g1 = _j(os.path.join(out, "groups", "g1.json"))
    assert [s["text_index"] for s in g1] == [6, 7, 8, 9]                        # continuation file joined
    d = {s["text_index"]: s["draft"] for s in g1}
    assert d[6].startswith("2155年 星期一") and d[9] == "**Trip** 笑了。"   # drafts are hints, not output
    md = open(os.path.join(out, "groups", "g1.md"), encoding="utf-8").read()
    assert groups[0]["files"] == [os.path.join(out, "groups", "g1.md")]
    assert "out_g1.jsonl" in md and "user_import check" in md and "=== ch 1" in md
    body = md.split("## 待处理段与用户原文")[1]
    zh = [l[4:] for l in body.splitlines() if l.startswith("ZH? ")]       # every user line once, in order
    assert zh == ["2155年 星期一", "地球", "Archer 走了进来。他立刻坐下了。", "T’Pol 扬起一侧眉毛，这很少见。", "**Trip** 笑了。"]
    assert "### 9\nEN: Trip laughed." in body and "---" not in body


def test_large_group_is_split_for_the_read_tool(tmp_path, monkeypatch):
    from ainiee_translate import review
    monkeypatch.setattr(review, "PART_TOKENS", 1)
    cache, out = _setup(tmp_path)
    g1 = _j(os.path.join(out, "groups.json"))[0]
    assert [os.path.basename(f) for f in g1["files"]] == ["g1.1.md", "g1.2.md", "g1.3.md", "g1.4.md"]
    assert all(os.path.exists(f) for f in g1["files"]) and not os.path.exists(os.path.join(out, "groups", "g1.md"))


def _write(out, g, rows):
    with open(os.path.join(out, "groups", f"out_{g}.jsonl"), "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


GOOD1 = [{"text_index": 6, "translated_text": "<b>2155年 星期一 地球</b>"},
         {"text_index": 7, "translated_text": "Archer 走了进来。他立刻坐下了。"},
         {"text_index": 8, "translated_text": "T’Pol 扬起一侧眉毛，这很少见。"},
         {"text_index": 9, "translated_text": "**Trip** 笑了。"}]


def test_check_enforces_verbatim_full_use_and_markup(tmp_path, capsys):
    cache, out = _setup(tmp_path)
    _write(out, "g1", GOOD1)
    capsys.readouterr()
    assert ui.main(["check", out, "g1"]) == 0 and capsys.readouterr().out.startswith("OK g1")
    bad = [dict(GOOD1[0], translated_text="2155年 星期一 地球"),                   # lost <b>
           dict(GOOD1[1], translated_text="Archer 走进来。他立刻坐下了。"),         # reworded
           {"text_index": 8, "missing": True}, GOOD1[3], {"text_index": 99, "translated_text": "x"}]
    _write(out, "g1", bad)
    assert ui.main(["check", out, "g1"]) == 1
    o = capsys.readouterr().out
    for s in ("6: <b> count 0 != source 1", "7: not a verbatim piece", "user line not used anywhere: T’Pol",
              "ids not in this group: [99]"):
        assert s in o, s


def test_merge_strips_markdown_and_collects_missing(tmp_path, capsys):
    cache, out = _setup(tmp_path)
    _write(out, "g1", GOOD1)
    _write(out, "g2", [{"text_index": 11, "translated_text": "Kir’Shara 不见了。"}])   # <i> missing -> fails
    assert ui.main(["merge", out]) == 1 and "['g2']" in capsys.readouterr().out
    assert ui.main(["merge", out, "--force"]) == 0
    rows = {json.loads(l)["text_index"]: json.loads(l)["translated_text"]
            for l in open(os.path.join(out, "final.jsonl"), encoding="utf-8")}
    assert rows[9] == "Trip 笑了。" and rows[5] == "第一章" and 11 not in rows
    assert _j(os.path.join(out, "missing.json")) == [11, 12, 13]

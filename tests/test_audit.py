from ainiee_translate import audit


def test_hard_empty_and_tag_mismatch():
    assert audit.hard_checks("Hello there.", "") == ["empty"]
    assert audit.hard_checks("<i>Closer,</i> he said.", "更近了。他说。") == ["tag_mismatch"]
    assert audit.hard_checks("<i>Closer,</i> he said.", "<i>更近了。</i>他说。") == []
    assert audit.hard_checks("<i>Closer,</i> he said.", "更近了。他说。", allow_tag_mismatch=True) == []


def test_soft_cjk_checks_only_fire_for_cjk_targets():
    src = "The room fell silent, and Marlow studied the letter for a long time."
    assert "halfwidth_punct" in audit.soft_checks(src, "房间里一片寂静,Marlow 端详着那封信。")
    assert "cjk_corner_quote" in audit.soft_checks(src, "「安静」他说。")
    assert "inner_space" in audit.soft_checks(src, "房间 里一片寂静。")
    # latin target: none of the CJK style checks apply
    assert audit.soft_checks(src, "La salle devint silencieuse, et Marlow étudia la lettre.") == []


def test_soft_identical_and_markup_leak():
    src = "The quick brown fox jumps over the lazy dog again today."
    assert "identical_untranslated" in audit.soft_checks(src, src)
    assert "markup_leak" in audit.soft_checks("a <b>b</b>", "甲 <b>乙</b> <span>丙</span>")
    assert "markup_leak" not in audit.soft_checks("a <b>b</b>", "甲 <b>乙</b>")   # real marks are fine


def test_lint_pair_skips_soft_when_empty():
    hard, soft = audit.lint_pair("Some source text here.", "")
    assert hard == ["empty"] and soft == []


def test_audit_items_groups_by_category():
    items = [{"text_index": 1, "source_text": "Hello.", "translated_text": "", "translation_status": 1},
             {"text_index": 2, "source_text": "Hi, there.", "translated_text": "你好,那边。", "translation_status": 1},
             {"text_index": 3, "source_text": "skip", "translated_text": "", "translation_status": 0}]
    rep = audit.audit_items(items)
    assert rep["empty"]["segments"] == [1]
    assert rep["halfwidth_punct"]["segments"] == [2]


def test_hard_token_mismatch_not_waivable():
    src = "He swore⟦1⟧ to return, as told in ⟦2⟧Part Two⟦/2⟧."
    ok = "他发誓⟦1⟧要回来，正如⟦2⟧第二部⟦/2⟧所述。"
    assert audit.hard_checks(src, ok) == []
    assert audit.hard_checks(src, "正如⟦2⟧第二部⟦/2⟧所述，他发誓⟦1⟧要回来。") == []   # 语序可变
    for bad in ("他发誓要回来，正如⟦2⟧第二部⟦/2⟧所述。",          # 丢脚注
                "他发誓⟦1⟧⟦1⟧要回来，正如⟦2⟧第二部⟦/2⟧所述。",     # 重复
                "他发誓⟦1⟧要回来，正如⟦/2⟧第二部⟦2⟧所述。",       # 先闭后开
                "他发誓⟦1⟧要回来⟦3⟧，正如⟦2⟧第二部⟦/2⟧所述。"):    # 编造
        assert audit.hard_checks(src, bad, allow_tag_mismatch=True) == ["token_mismatch"], bad
    assert audit.hard_checks("Plain.", "平文⟦1⟧。") == ["token_mismatch"]
    assert "markup_leak" not in audit.soft_checks(src, ok)


def test_marks_closed_out_of_order_or_crossing_are_a_tag_mismatch():
    src = "The <i>Kingfisher</i> sailed."
    assert audit.hard_checks(src, "<i>翠鸟号</i>起航了。") == []
    assert audit.hard_checks(src, "</i>翠鸟号<i>起航了。") == ["tag_mismatch"]          # same counts, reversed
    assert audit.hard_checks("<i>a <b>b</b></i>", "<i>甲<b>乙</i></b>") == ["tag_mismatch"]  # crossing each other
    assert audit.hard_checks("<i>a <b>b</b></i>", "<i>甲<b>乙</b></i>") == []
    # crossing a ⟦n⟧…⟦/n⟧ link pair; a lone ⟦2⟧ atom may sit anywhere
    link = "⟦1⟧Part <i>Two</i>⟦/1⟧ here⟦2⟧"
    assert audit.hard_checks(link, "⟦1⟧第<i>二⟦/1⟧</i>部⟦2⟧") == ["tag_mismatch"]
    assert audit.hard_checks(link, "⟦1⟧第<i>二⟦2⟧</i>部⟦/1⟧") == []
    # a count exception (title moved from <i> to 《》) does not excuse broken nesting
    assert audit.hard_checks(src, "《翠鸟号》起航了。", allow_tag_mismatch=True) == []
    assert audit.hard_checks(src, "</i>翠鸟号<i>起航了。", allow_tag_mismatch=True) == ["tag_mismatch"]
    # a source that is itself crossed (legacy parse) is only held to the count rule
    assert audit.hard_checks("<i>a<b>b</i>c</b>", "<i>甲<b>乙</i>丙</b>") == []


def _it(i, s, t, st=1):
    return {"text_index": i, "source_text": s, "translated_text": t, "translation_status": st}


def test_same_source_diff_reports_long_repeats_translated_differently():
    long_src = "<b>The early twenty-fifth century Terrebonne Parish, Louisiana</b>"
    items = [_it(1, long_src, "<b>二十五世纪初 路易斯安那州特勒博恩堂区</b>"),
             _it(2, "The early twenty-fifth century   Terrebonne Parish, Louisiana", "二十五世纪初 路易斯安那州特勒博恩堂区"),  # same after normalising
             _it(3, long_src, "<b>二十五世纪早期 路易斯安那州泰勒邦县</b>"),
             _it(4, "Yes, sir.", "是，长官。"), _it(5, "Yes, sir.", "遵命，长官。"),                     # short: allowed to differ
             _it(6, long_src, "", 0)]                                                               # untranslated: ignored
    rep = audit.audit_items(items)
    row = rep["same_source_diff"]
    assert row["count"] == 1 and sorted(row["segments"]) == [1, 2, 3]
    assert [v["segments"] for v in row["groups"][0]["variants"]] == [[1, 2], [3]]
    assert "batch apply" in row["fix"] and "same_source_diff" in audit.HARD_KINDS


def test_same_source_diff_quiet_when_consistent():
    s = "Feeling unaccountably calmed by the knowledge that the deed was done, he slept."
    assert "same_source_diff" not in audit.audit_items([_it(1, s, "他睡了。"), _it(2, s, "他 睡了。", 2)])

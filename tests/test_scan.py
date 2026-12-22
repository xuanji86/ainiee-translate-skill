from ainiee_translate import scan


def test_inconsistent_flags_single_slip():
    # 'Hale' kept English in two segments, transliterated in a third -> highest-signal bucket.
    items = [
        {"text_index": 1, "source_text": "Hale waited.", "translated_text": "Hale 在等。", "translation_status": 1},
        {"text_index": 2, "source_text": "Then Hale spoke.", "translated_text": "然后 Hale 开口。", "translation_status": 2},
        {"text_index": 3, "source_text": "Hale left.", "translated_text": "黑尔离开了。", "translation_status": 1},
    ]
    out = scan.discover_proper_nouns(items, locked={"characters": [{"render": "Pell"}]})
    inc = {r["token"]: r for r in out["inconsistent"]}
    assert "Hale" in inc and inc["Hale"]["segments"] == [3] and inc["Hale"]["preserved"] == 2


def test_never_preserved_bucket_for_always_transliterated():
    items = [{"text_index": 5, "source_text": "When Tamsin arrived.",
              "translated_text": "塔姆辛到来时。", "translation_status": 2}]
    out = scan.discover_proper_nouns(items, locked=None)
    assert any(r["token"] == "Tamsin" for r in out["never_preserved"])
    assert out["inconsistent"] == []


def test_glossary_known_names_are_ignored():
    items = [{"text_index": 6, "source_text": "Pell nodded.", "translated_text": "萨姆点头。",
              "translation_status": 1}]
    out = scan.discover_proper_nouns(items, locked={"characters": [{"render": "Pell"}]})
    assert all(r["token"] != "Pell" for r in out["inconsistent"] + out["never_preserved"])


def test_possessives_are_skipped():
    items = [{"text_index": 7, "source_text": "Benedek's order.", "translated_text": "命令。",
              "translation_status": 1}]
    out = scan.discover_proper_nouns(items, locked=None)
    assert all("'" not in r["token"] and "’" not in r["token"]
               for r in out["inconsistent"] + out["never_preserved"])


def test_finds_merged_source_tokens_low_noise():
    items = [{"text_index": 4,
              "source_text": "She dropped thenaiskosfragment near speciesDraco; another one.",
              "translated_text": "她放下了它。", "translation_status": 1}]
    tokens = {r["token"] for r in scan.find_merged_tokens(items)}
    assert "thenaiskosfragment" in tokens  # long run
    assert "speciesDraco" in tokens        # camelCase transition
    assert "another" not in tokens         # ordinary word must NOT be flagged


def test_finds_untranslated_glossary_term_left_in_english():
    # Coastguard→海岸警卫队 applied in one segment, left as English in another.
    locked = {"terms": [{"src": "Coastguard", "dst": "海岸警卫队", "category": "org"},
                        {"src": "Highmark", "dst": "Highmark", "keep_source": True}]}
    items = [
        {"text_index": 1, "source_text": "loyal to Coastguard", "translated_text": "忠于海岸警卫队", "translation_status": 1},
        {"text_index": 2, "source_text": "loyal to Coastguard", "translated_text": "忠于的是 Coastguard", "translation_status": 2},
        {"text_index": 3, "source_text": "from Highmark", "translated_text": "来自 Highmark", "translation_status": 1},
    ]
    out = scan.find_untranslated_terms(items, locked)
    rows = {r["src"]: r for r in out}
    assert "Coastguard" in rows and rows["Coastguard"]["segments"] == [2]  # only the leaked one
    assert "Highmark" not in rows  # keep_source term must NOT be flagged


def test_finds_stray_latin_hallucinated_token():
    # "Lt" appears in the translation but nowhere in the source -> hallucinated insertion.
    items = [
        {"text_index": 1, "source_text": "the guard turned briskly",
         "translated_text": "Lt 迅速转身", "translation_status": 2},
        {"text_index": 2, "source_text": "Okafor reached for it",
         "translated_text": "Okafor 伸手去拿", "translation_status": 1},  # Okafor IS in source -> not stray
    ]
    out = scan.find_stray_latin(items, locked=None)
    tokens = {r["token"] for r in out}
    assert "Lt" in tokens
    assert "Okafor" not in tokens


def test_stray_latin_case_insensitive_and_glossary_aware():
    items = [
        # HUD vs hud: case difference must NOT be flagged
        {"text_index": 3, "source_text": "she held the hud", "translated_text": "她举着 HUD",
         "translation_status": 1},
        # glossary-known name absent from this segment's source is trusted (not flagged)
        {"text_index": 4, "source_text": "she nodded", "translated_text": "Mara 点头",
         "translation_status": 1},
    ]
    out = scan.find_stray_latin(items, locked={"characters": [{"render": "Mara"}]})
    tokens = {r["token"] for r in out}
    assert "HUD" not in tokens
    assert "Mara" not in tokens


def test_merges_skip_untranslated():
    items = [{"text_index": 5, "source_text": "thenaiskosfragment",
              "translated_text": "", "translation_status": 0}]
    assert scan.find_merged_tokens(items) == []


def test_untranslated_terms_with_a_glossary_larger_than_the_regex_cache():
    locked = {"terms": [{"src": f"filler{n}", "dst": "x"} for n in range(600)]
                       + [{"src": "Coastguard", "dst": "海岸警卫队"}, {"src": "Smith’s Yard", "dst": "史密斯船坞"},
                          {"src": "guard", "dst": "卫兵"}]}
    items = [{"text_index": 1, "translation_status": 1, "source_text": "The Coastguard came.", "translated_text": "Coastguard 来了。"},
             {"text_index": 2, "translation_status": 2, "source_text": "At Smith's Yard.", "translated_text": "在 Smith's Yard。"},
             {"text_index": 3, "translation_status": 1, "source_text": "The Coastguard left.", "translated_text": "海岸警卫队走了。"}]
    got = {r["src"]: r["segments"] for r in scan.find_untranslated_terms(items, locked)}
    assert got == {"Coastguard": [1], "Smith’s Yard": [2]}      # whole words only: "guard" inside Coastguard is no hit


def test_pending_hides_ordinary_english_by_default(tmp_path, make_project, capsys, monkeypatch):
    from ainiee_translate import cache_io
    words = tmp_path / "words"
    words.write_text("Harry\nharry\nstare\nbig\nparty\ntry\nbear\nship\ndeck\nthe\nat\nand\nin\n")
    monkeypatch.setattr(scan, "WORD_LISTS", (str(words),))
    monkeypatch.setattr(scan.ordinary_words, "__defaults__", ((str(words),),))
    src = "The bigger parties stared, trying to find Harry and Harry's nanogel; the bear stared at Harry in the holodeck."
    proj = make_project(sources=[src] * 3)
    p = str(tmp_path / "cache.json")
    cache_io.save_cache(proj, p)
    scan.main([p, "--mode", "pending", "--json"])
    cap = capsys.readouterr()
    import json
    got = {r["token"] for r in json.loads(cap.out)["pending_terms"]}
    assert got == {"harry", "nanogel", "holodeck"} and "ordinary English word(s) hidden" in cap.err
    scan.main([p, "--mode", "pending", "--json", "--all-words"])
    assert {"stared", "parties", "bigger", "nanogel"} <= {r["token"] for r in json.loads(capsys.readouterr().out)["pending_terms"]}
    monkeypatch.setattr(scan.ordinary_words, "__defaults__", ((str(tmp_path / "none"),),))   # no word list: say so, hide nothing
    scan.main([p, "--mode", "pending", "--json"])
    cap = capsys.readouterr()
    assert "no word list" in cap.err and "stared" in cap.out

"""Stable ids, homonyms told apart by notes, recognition-only aliases."""
from ainiee_translate import glossary, verify
from ainiee_translate.batch import glossary_tsv


def _item(src, tgt, i=1):
    return {"text_index": i, "source_text": src, "translated_text": tgt, "translation_status": 1}


def test_assign_ids_keeps_existing_and_dedupes():
    locked = {"characters": [{"canonical": "Ada Venn", "render": "Ada Venn"},
                             {"canonical": "Ada  Venn", "render": "Ada Venn", "id": "c.keep"}],
              "terms": [{"src": "Lantern Guild", "dst": "灯会"}, {"src": "lantern guild", "dst": "灯会"}]}
    assert glossary.assign_ids(locked) == 3
    ids = [e["id"] for g in ("characters", "terms") for e in locked[g]]
    assert ids == ["c.ada-venn", "c.keep", "t.lantern-guild", "t.lantern-guild-2"]
    assert glossary.assign_ids(locked) == 0


def test_duplicate_id_is_linted():
    locked = {"characters": [{"canonical": "Ada", "render": "Ada", "id": "x"}],
              "terms": [{"src": "keel", "dst": "龙骨", "id": "x"}]}
    assert any(i["kind"] == "duplicate_id" for i in glossary.lint_locked(locked))


def test_homonym_terms_need_notes_then_accept_either_rendering():
    terms = [{"src": "Spire", "dst": "尖塔"}, {"src": "Spire", "dst": "斯拜尔号"}]
    assert any(i["kind"] == "duplicate_term" for i in glossary.lint_locked({"terms": terms}))
    terms[0]["note"], terms[1]["note"] = "the building", "the ship"
    assert not any(i["kind"] == "duplicate_term" for i in glossary.lint_locked({"terms": terms}))
    # either sense satisfies verify; neither is a term_missing
    issues = verify.check_items([_item("The Spire sailed.", "斯拜尔号起航了。")], {"terms": terms})
    assert not issues


def test_shared_alias_ok_when_both_people_have_notes():
    chars = [{"canonical": "Tom Hale", "render": "Tom Hale", "aliases": ["Hale"]},
             {"canonical": "Rita Hale", "render": "Rita Hale", "aliases": ["Hale"]}]
    assert any(i["kind"] == "alias_collides" for i in glossary.lint_locked({"characters": chars}))
    chars[0]["note"], chars[1]["note"] = "the father", "the daughter"
    assert not any(i["kind"] == "alias_collides" for i in glossary.lint_locked({"characters": chars}))


def test_recognition_only_alias_requires_render_and_flags_its_own_use():
    locked = {"characters": [{"canonical": "James Marlow", "render": "James Marlow",
                              "aliases": ["Marlow"], "recognition_only": ["Jimmy"]}]}
    ok = verify.check_items([_item("Jimmy waved.", "James Marlow 挥了挥手。")], locked)
    assert ok == []
    kept = verify.check_items([_item("Jimmy waved.", "Jimmy 挥了挥手。")], locked)
    assert {i["kind"] for i in kept} == {"name_not_preserved", "discouraged_name"}
    # recognized everywhere a name is looked up
    assert glossary.filter_locked(locked, ["Jimmy left."])["_meta"]["kept"]["characters"] == 1
    assert "Jimmy\tJames Marlow" in glossary_tsv(locked)


def test_recognition_only_overlapping_accepted_alias_is_linted():
    locked = {"characters": [{"canonical": "Ada", "render": "Ada", "aliases": ["Addie"],
                              "recognition_only": ["Addie"]}]}
    assert any(i["kind"] == "recognition_only_also_accepted" for i in glossary.lint_locked(locked))


def test_term_aliases_are_matched_and_filtered():
    locked = {"terms": [{"src": "Ravensguard", "aliases": ["Raven Guard"], "dst": "鸦卫军"}]}
    issues = verify.check_items([_item("The Raven Guard came.", "他们来了。")], locked)
    assert [i["kind"] for i in issues] == ["term_missing"]
    assert glossary.filter_locked(locked, ["the Raven Guard"])["_meta"]["kept"]["terms"] == 1


def test_merge_newterms_assigns_ids():
    locked = {"terms": [{"src": "keel", "dst": "龙骨", "id": "t.keel"}]}
    glossary.merge_newterms(locked, ["Keelhaven"])
    assert locked["terms"][-1]["id"] == "t.keelhaven"

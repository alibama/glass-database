import sqlite3

from central import intake


def test_draft_round_trip_and_clear():
    c = sqlite3.connect(":memory:")
    assert intake.load_draft(c, "a@b.org", "artist") == {}
    intake.save_draft(c, "A@B.org", "artist", {"artist_name": "Ann", "roles": ["Gaffer"], "bogus": "x", "website": ""})
    assert intake.load_draft(c, "a@b.org", "artist") == {"artist_name": "Ann", "roles": ["Gaffer"]}
    assert intake.load_draft(c, "a@b.org", "studio") == {}          # one draft per sheet
    intake.clear_draft(c, "a@b.org", "artist")
    assert intake.load_draft(c, "a@b.org", "artist") == {}
    intake.save_draft(c, "", "artist", {"artist_name": "Ann"})       # not signed in: nothing kept
    assert c.execute("SELECT COUNT(*) FROM intake_drafts").fetchone()[0] == 0


def test_missing_required_names_only_the_empty_ones():
    vals = {"student_name": "Sam", "mentor_name": "  ", "relation": None}
    miss = intake.missing_required("lineage", vals)
    assert "mentor_name" in miss and "student_name" not in miss
    req = {f["name"] for f in intake.data_fields("lineage") if f["required"]}
    assert set(miss) <= req

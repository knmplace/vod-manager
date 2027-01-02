"""Non-primary-language titles (e.g. Spanish) can export under one automatic
"<Language> Movies" / "<Language> Series" category each, with the same tmdb_id as
the English copy. Export-time remap only: placements are never moved.
Behind a user toggle that defaults to OFF."""
import pytest

import config
import vod_db
import xc_server


AUTO = "language_auto"


@pytest.fixture()
def on(db):
    config.save_language_categories_enabled(True)
    return db


def _movie_source(db, mid, pid, sid, language):
    db.add_movie_source(mid, pid, sid)
    conn = db._connect()
    with conn:
        conn.execute("UPDATE movie_sources SET raw_name=?, language=? WHERE movie_id=? AND provider_stream_id=?",
                     ("title", language, mid, sid))
    conn.close()


def _series_source(db, series_id, pid, provider_series_id, language):
    conn = db._connect()
    with conn:
        conn.execute(
            "INSERT INTO series_sources (series_id, provider_id, provider_series_id, raw_name, language, added_at, last_seen_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (series_id, pid, provider_series_id, "title", language, "2026-01-01", "2026-01-01"))
    conn.close()


def _provider(db, name):
    return db.upsert_provider(name, f"http://{name}.invalid", "u", "p")


def _movie(db, name, languages, categories, tmdb_id=None):
    mid = db.upsert_movie(name, 2020, tmdb_id=tmdb_id)
    pid = _provider(db, f"prov-{name}")
    for n, lang in enumerate(languages):
        _movie_source(db, mid, pid, f"{name}-{n}", lang)
    for cat in categories:
        db.place_movie_in_category(mid, cat)
    return mid


def _series(db, name, languages, categories, tmdb_id=None):
    sid = db.upsert_series(name, 2020, tmdb_id=tmdb_id)
    pid = _provider(db, f"prov-{name}")
    for n, lang in enumerate(languages):
        _series_source(db, sid, pid, f"{name}-{n}", lang)
    for cat in categories:
        db.place_series_in_category(sid, cat)
    return sid


def _placement_ids(db, table, col, item_id):
    conn = db._connect()
    try:
        return sorted(r[0] for r in conn.execute(
            f"SELECT export_{'stream' if table.startswith('movie') else 'series'}_id FROM {table} WHERE {col}=?",
            (item_id,)).fetchall())
    finally:
        conn.close()


def _category_named(db, name, content_type):
    return db.get_category_by_name(name, content_type)


def _rows_for(rows, movie_id):
    return [r for r in rows if r["movie_id"] == movie_id]


def _names_for(rows, movie_id):
    return [r["category_name"] for r in _rows_for(rows, movie_id)]


# ── Toggle ───────────────────────────────────────────────────────────────────

def test_toggle_defaults_off(db):
    assert config.get_language_categories_enabled() is False


def test_off_exports_exactly_as_today(db):
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "Off Es", ["ES"], [action, drama])

    rows = db.get_movie_export_rows()

    assert sorted(_names_for(rows, mid)) == ["Action", "Drama"]
    assert _category_named(db, "Spanish Movies", "movie") is None


def test_off_on_off_restores_the_original_export(on):
    db = on
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "Cycle Es", ["ES"], [action, drama])
    mid_en = _movie(db, "Cycle En", ["EN"], [action])

    def snapshot():
        rows = db.get_movie_export_rows()
        return sorted((r["movie_id"], r["category_name"], r["export_stream_id"]) for r in rows)

    config.save_language_categories_enabled(False)
    original = snapshot()
    config.save_language_categories_enabled(True)
    remapped = snapshot()
    config.save_language_categories_enabled(False)

    assert remapped != original
    assert snapshot() == original
    assert [n for (m, n, _) in original if m == mid] == ["Action", "Drama"]
    assert [n for (m, n, _) in original if m == mid_en] == ["Action"]


def test_off_hides_auto_category_from_xc_and_counts(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Hide Me", ["ES"], [action])
    db.ensure_language_categories("movie")
    assert "Spanish Movies" in [c["category_name"] for c in xc_server._handle_player_api_action("get_vod_categories", {}, {})]

    config.save_language_categories_enabled(False)

    names = [c["category_name"] for c in xc_server._handle_player_api_action("get_vod_categories", {}, {})]
    assert "Spanish Movies" not in names
    assert "Action" in names
    counts = {c["name"]: c["item_count"] for c in db.list_categories("movie", with_counts=True)}
    assert counts["Spanish Movies"] == 0


def test_off_keeps_auto_category_row_and_user_placements(on):
    db = on
    action = db.upsert_category("Action", "movie")
    mid = _movie(db, "Keep Me", ["ES"], [action])
    db.ensure_language_categories("movie")
    language = _category_named(db, "Spanish Movies", "movie")
    db.place_movie_in_category(mid, language["id"])
    before = _placement_ids(db, "movie_category_placements", "movie_id", mid)

    config.save_language_categories_enabled(False)

    assert _category_named(db, "Spanish Movies", "movie") is not None
    assert _placement_ids(db, "movie_category_placements", "movie_id", mid) == before


# ── Movie and series remap (toggle on) ───────────────────────────────────────

def test_spanish_only_movie_exports_once_under_spanish_movies(on):
    db = on
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "Solo Es", ["ES"], [action, drama])

    rows = _rows_for(db.get_movie_export_rows(), mid)

    assert len(rows) == 1
    assert rows[0]["category_name"] == "Spanish Movies"
    assert rows[0]["category_id"] == _category_named(db, "Spanish Movies", "movie")["id"]
    assert rows[0]["name_suffix"] == ""


def test_spanish_only_series_exports_once_under_spanish_shows(on):
    db = on
    drama = db.upsert_category("Drama Series", "series")
    crime = db.upsert_category("Crime Series", "series")
    sid = _series(db, "Solo Show", ["ES"], [drama, crime])

    rows = [r for r in db.get_series_export_rows() if r["series_id"] == sid]

    assert len(rows) == 1
    assert rows[0]["category_name"] == "Spanish Series"


def test_multi_category_title_listed_once_with_lowest_active_export_id(on):
    db = on
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "Two Cats", ["ES"], [action, drama])
    placement_ids = _placement_ids(db, "movie_category_placements", "movie_id", mid)

    rows = _rows_for(db.get_movie_export_rows(), mid)

    assert len(rows) == 1
    assert rows[0]["export_stream_id"] == placement_ids[0]


def test_lowest_id_ignores_a_disabled_genre_category(on):
    db = on
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "Disabled Genre", ["ES"], [action, drama])
    db.set_category_active(action, False)
    conn = db._connect()
    lowest_active = min(r[0] for r in conn.execute(
        "SELECT export_stream_id FROM movie_category_placements WHERE movie_id=? AND category_id=?",
        (mid, drama)).fetchall())
    conn.close()

    rows = _rows_for(db.get_movie_export_rows(), mid)

    assert len(rows) == 1
    assert rows[0]["export_stream_id"] == lowest_active


def test_primary_mixed_multi_and_unknown_titles_are_unchanged(on):
    db = on
    action = db.upsert_category("Action", "movie")
    titles = {
        "primary": _movie(db, "Primary", ["EN"], [action]),
        "mixed": _movie(db, "Mixed", ["EN", "ES"], [action]),
        "multi": _movie(db, "Multi", ["ES", "MULTI"], [action]),
        "unknown": _movie(db, "Unknown", ["ES", ""], [action]),
        "foreign": _movie(db, "Foreign", ["FR"], [action]),
    }

    config.save_language_categories_enabled(True)
    on_rows = db.get_movie_export_rows()
    config.save_language_categories_enabled(False)
    off_rows = db.get_movie_export_rows()

    for name, mid in titles.items():
        assert _rows_for(on_rows, mid) == _rows_for(off_rows, mid), name
    assert _names_for(on_rows, titles["primary"]) == ["Action"]
    assert _names_for(on_rows, titles["mixed"]) == ["Action"]
    assert _category_named(db, "Spanish Movies", "movie") is None


def test_language_codes_are_normalised(on):
    db = on
    config.save_primary_language("EN")
    assert vod_db._normalize_language_code("'ES") == "ES"
    assert vod_db._normalize_language_code("ES-") == "ES"
    assert vod_db._normalize_language_code("eng") == "EN"
    assert vod_db._normalize_language_code(None) == ""
    action = db.upsert_category("Action", "movie")
    spanish = _movie(db, "Clean Spanish", ["es"], [action])
    english = _movie(db, "Clean English", ["ENG"], [action])

    lang_map = db._pure_language_map("movie")

    assert lang_map.get(spanish) == "ES"
    assert english not in lang_map


def test_placements_are_not_moved(on):
    db = on
    action = db.upsert_category("Action", "movie")
    mid = _movie(db, "Stay Put", ["ES"], [action])
    conn = db._connect()
    before = [tuple(r) for r in conn.execute(
        "SELECT movie_id, category_id, export_stream_id FROM movie_category_placements ORDER BY id").fetchall()]
    conn.close()

    db.get_movie_export_rows()
    db.list_categories(with_counts=True)

    conn = db._connect()
    after = [tuple(r) for r in conn.execute(
        "SELECT movie_id, category_id, export_stream_id FROM movie_category_placements ORDER BY id").fetchall()]
    conn.close()
    assert before == after
    assert before[0][0] == mid


# ── By-id consistency ────────────────────────────────────────────────────────

def test_by_id_reports_same_category_and_every_old_id_resolves(on):
    db = on
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "By Id", ["ES"], [action, drama])
    old_ids = _placement_ids(db, "movie_category_placements", "movie_id", mid)
    listed = _rows_for(db.get_movie_export_rows(), mid)[0]

    for old_id in old_ids:
        row = db.get_movie_export_row_by_stream_id(old_id)
        assert row is not None, old_id
        assert row["movie_id"] == mid
        assert row["category_id"] == listed["category_id"]
        assert row["category_name"] == "Spanish Movies"


def test_series_by_export_id_matches_list(on):
    db = on
    drama = db.upsert_category("Drama Series", "series")
    crime = db.upsert_category("Crime Series", "series")
    sid = _series(db, "By Id Show", ["ES"], [drama, crime])
    old_ids = _placement_ids(db, "series_category_placements", "series_id", sid)
    listed = [r for r in db.get_series_export_rows() if r["series_id"] == sid][0]

    for old_id in old_ids:
        row = db.get_series_export_row_by_export_id(old_id)
        assert row is not None, old_id
        assert row["series_id"] == sid
        assert row["category_id"] == listed["category_id"]
        assert row["category_name"] == "Spanish Series"


# ── Xc surface, allowlists, disabling ────────────────────────────────────────

def test_xc_vod_categories_include_the_language_category(on):
    db = on
    db.upsert_category("Action", "movie")
    _movie(db, "Cat List", ["ES"], [db.upsert_category("Drama", "movie")])

    names = [c["category_name"] for c in xc_server._handle_player_api_action("get_vod_categories", {}, {})]

    assert "Spanish Movies" in names


def test_xc_series_categories_include_the_language_category(on):
    db = on
    _series(db, "Cat List Show", ["ES"], [db.upsert_category("Drama Series", "series")])

    names = [c["category_name"] for c in xc_server._handle_player_api_action("get_series_categories", {}, {})]

    assert "Spanish Series" in names


def test_vod_streams_allowlist_applies_to_the_language_category(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Allow Me", ["ES"], [action])
    db.ensure_language_categories("movie")
    language_id = _category_named(db, "Spanish Movies", "movie")["id"]

    genre_only = xc_server._handle_player_api_action("get_vod_streams", {}, {"category_allowlist": str(action)})
    with_language = xc_server._handle_player_api_action("get_vod_streams", {}, {"category_allowlist": str(language_id)})

    assert [s for s in genre_only if s["name"].startswith("Allow Me")] == []
    assert len([s for s in with_language if s["name"].startswith("Allow Me")]) == 1


def test_series_allowlist_applies_to_the_language_category(on):
    db = on
    drama = db.upsert_category("Drama Series", "series")
    sid = _series(db, "Allow Show", ["ES"], [drama])
    db.ensure_language_categories("series")
    language_id = _category_named(db, "Spanish Series", "series")["id"]

    assert xc_server._series_allowed({"category_allowlist": str(language_id)}, sid)
    assert not xc_server._series_allowed({"category_allowlist": str(drama)}, sid)


def test_disabled_language_category_hides_titles(on):
    db = on
    action = db.upsert_category("Action", "movie")
    mid = _movie(db, "Hidden", ["ES"], [action])
    assert _category_named(db, "Spanish Movies", "movie") is None  # created only when needed
    db.ensure_language_categories("movie")
    language_id = _category_named(db, "Spanish Movies", "movie")["id"]
    db.set_category_active(language_id, False)
    old_id = _placement_ids(db, "movie_category_placements", "movie_id", mid)[0]

    assert _rows_for(db.get_movie_export_rows(), mid) == []
    assert db.get_movie_export_row_by_stream_id(old_id) is None


# ── Category row creation ────────────────────────────────────────────────────

def test_repeated_calls_create_the_category_once(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Once A", ["ES"], [action])
    _movie(db, "Once B", ["ES"], [action])

    for _ in range(3):
        db.get_movie_export_rows()
        db.ensure_language_categories("movie")
        db.list_categories("movie", with_counts=True)

    assert len([c for c in db.list_categories("movie") if c["name"] == "Spanish Movies"]) == 1


def test_auto_category_is_marked(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Marked", ["ES"], [action])

    db.get_movie_export_rows()

    assert _category_named(db, "Spanish Movies", "movie")["sync_source"] == AUTO


def test_no_language_category_when_no_title_needs_it(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Plain", ["EN"], [action])

    db.get_movie_export_rows()
    db.ensure_language_categories("movie")

    assert _category_named(db, "Spanish Movies", "movie") is None


def test_list_categories_counts_language_titles(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Count A", ["ES"], [action])
    _movie(db, "Count B", ["ES"], [action])
    _movie(db, "Count C", ["EN"], [action])

    counts = {c["name"]: c["item_count"] for c in db.list_categories("movie", with_counts=True)}

    assert counts["Spanish Movies"] == 2


# ── Pre-existing smart categories named "Spanish Movies" / "Spanish Series" ──

def _smart(db, name, content_type, rule):
    import json
    return db.upsert_category(name, content_type, is_smart=True, rule_json=json.dumps(rule))


def test_preexisting_smart_spanish_movies_is_reused_not_duplicated(on):
    db = on
    rule = {"match_all": True}
    smart_id = _smart(db, "Spanish Movies", "movie", rule)
    action = db.upsert_category("Action", "movie")
    spanish_only = _movie(db, "Smart Only", ["ES"], [smart_id])
    mixed = _movie(db, "Smart Mixed", ["EN", "ES"], [smart_id, action])

    # A full rule re-evaluation, with pruning as after a rule edit (prune=True).
    db.evaluate_smart_category(smart_id, prune=True)
    db.get_movie_export_rows()
    db.ensure_language_categories("movie")

    named = [c for c in db.list_categories("movie") if c["name"] == "Spanish Movies"]
    assert len(named) == 1
    assert named[0]["id"] == smart_id
    import json
    assert json.loads(named[0]["rule_json"]) == rule  # the rule itself is untouched
    rows = db.get_movie_export_rows()
    assert [r["category_id"] for r in _rows_for(rows, spanish_only)] == [smart_id]
    assert sorted(_names_for(rows, mixed)) == ["Action", "Spanish Movies"]  # EN copy present: not remapped, no duplicate


def test_prune_never_duplicates_a_remapped_title(on):
    db = on
    smart_id = _smart(db, "Spanish Movies", "movie", {"match_all": True})
    action = db.upsert_category("Action", "movie")
    drama = db.upsert_category("Drama", "movie")
    mid = _movie(db, "Pruned Es", ["ES"], [smart_id, action, drama])

    db.evaluate_smart_category(smart_id, prune=True)
    rows = _rows_for(db.get_movie_export_rows(), mid)

    assert len(rows) == 1
    assert rows[0]["category_id"] == smart_id
    assert rows[0]["category_name"] == "Spanish Movies"


def test_preexisting_smart_spanish_series_is_reused_not_duplicated(on):
    db = on
    smart_id = _smart(db, "Spanish Series", "series", {"match_all": True})
    drama = db.upsert_category("Drama Series", "series")
    sid = _series(db, "Smart Show", ["ES"], [smart_id, drama])

    db.evaluate_smart_category(smart_id, prune=True)
    rows = [r for r in db.get_series_export_rows() if r["series_id"] == sid]

    assert len(rows) == 1
    assert rows[0]["category_id"] == smart_id
    assert len([c for c in db.list_categories("series") if c["name"] == "Spanish Series"]) == 1


# ── Manual/scheduled list sync must never walk the automatic language categories ──

def test_list_sync_skips_language_categories(on):
    db = on
    action = db.upsert_category("Action", "movie")
    _movie(db, "Sync Skip", ["ES"], [action])
    db.ensure_language_categories("movie")
    assert _category_named(db, "Spanish Movies", "movie")["sync_source"] == AUTO
    db.set_category_sync_sources(action, ["mdblist:1"])

    names = [c["name"] for c in db.list_sync_categories()]

    assert "Action" in names
    assert "Spanish Movies" not in names

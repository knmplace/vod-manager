"""The mismatch report caps after filtering, so unknown-only rows cannot hide real mismatches."""

import inspect
import json

import config


def _source(db, pid, name, tags, checked_at, configured="AR"):
    mid = db.upsert_movie(name, 2020)
    db.add_movie_source(mid, pid, name)
    conn = db._connect()
    sid = conn.execute("SELECT id FROM movie_sources WHERE movie_id=?", (mid,)).fetchone()["id"]
    conn.execute(
        "UPDATE movie_sources SET language=?, language_probe_status='observed', "
        "language_probe_languages=?, language_probed_at=? WHERE id=?",
        (configured, json.dumps(tags), checked_at, sid))
    conn.commit()
    conn.close()
    return sid


def _setup(db):
    config.save_enabled_languages(["EN", "ES"])
    return db.upsert_provider("prov", "http://example.com", "user", "pass")


def test_newer_unknown_and_matching_rows_do_not_hide_older_mismatches(db):
    pid = _setup(db)
    wanted = _source(db, pid, "Old Mismatch", ["ES", "TR"], "2026-01-01T00:00:00+00:00")
    for i in range(3):
        _source(db, pid, f"Unknown {i}", ["UNKNOWN"], f"2026-02-0{i + 1}T00:00:00+00:00")
        _source(db, pid, f"Matches {i}", ["EN"], f"2026-03-0{i + 1}T00:00:00+00:00", configured="EN")
    report = db.list_language_mismatches(limit=2)
    assert [r["source_id"] for r in report["results"]] == [wanted]
    assert report["count"] == 1


def test_count_is_the_total_and_results_are_the_newest_across_movies_and_episodes(db):
    pid = _setup(db)
    older = _source(db, pid, "Older", ["ES"], "2026-01-01T00:00:00+00:00")
    newer = _source(db, pid, "Newer", ["ES"], "2026-03-01T00:00:00+00:00")
    series_id = db.upsert_series("Show", 2020)
    episode_id = db.add_episode(series_id, 1, 1, "Pilot")
    episode_source = db.add_episode_source(episode_id, pid, "ep", "mkv")
    conn = db._connect()
    conn.execute(
        "UPDATE episode_sources SET language='AR', language_probe_status='observed', "
        "language_probe_languages='[\"ES\"]', language_probed_at='2026-02-01T00:00:00+00:00' WHERE id=?",
        (episode_source,))
    conn.commit()
    conn.close()
    report = db.list_language_mismatches(limit=2)
    assert [(r["kind"], r["source_id"]) for r in report["results"]] == [("movie", newer), ("episode", episode_source)]
    assert report["count"] == 3
    assert older not in [r["source_id"] for r in report["results"] if r["kind"] == "movie"]


def test_report_shows_up_to_3000_by_default(db):
    assert inspect.signature(db.list_language_mismatches).parameters["limit"].default == 3000

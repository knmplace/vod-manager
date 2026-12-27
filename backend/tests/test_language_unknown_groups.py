"""Unknown Language Review lists a title once per provider instead of once per file."""
import pytest


def _unknown(db, kind, source_id, checked_at):
    db.set_source_language_probe(kind, source_id, ["UNKNOWN"], "observed", "embedded_audio_tags", "low")
    table = "movie_sources" if kind == "movie" else "episode_sources"
    conn = db._connect()
    conn.execute(f"UPDATE {table} SET language_probed_at=? WHERE id=?", (checked_at, source_id))
    conn.commit()
    conn.close()


def _provider(db, name):
    return db.upsert_provider(name, "", "", "", provider_type="library")


def _movie_entries(db, pid, movie_id, prefix, count, day=1):
    ids = []
    for index in range(count):
        stream_id = f"{prefix}-{index}"
        db.add_movie_source(movie_id, pid, stream_id, "mkv")
        conn = db._connect()
        sid = conn.execute("SELECT id FROM movie_sources WHERE provider_id=? AND provider_stream_id=?",
                           (pid, stream_id)).fetchone()["id"]
        conn.close()
        _unknown(db, "movie", sid, f"2030-01-{day:02d}T00:00:{index:02d}Z")
        ids.append(sid)
    return ids


def _sources(rows):
    return [{"kind": "movie", "source_id": sid} for sid in rows]


def test_repeated_entries_of_one_title_are_listed_once_per_provider(db):
    a, b = _provider(db, "a"), _provider(db, "b")
    movie = db.upsert_movie("Repeated", 2024)
    ids_a = _movie_entries(db, a, movie, "a", 3, day=1)
    ids_b = _movie_entries(db, b, movie, "b", 1, day=2)

    report = db.list_language_unknowns()

    assert report["count"] == 4
    assert report["provider_counts"] == {"a": 3, "b": 1}
    rows = {row["provider_name"]: row for row in report["results"]}
    assert len(report["results"]) == 2
    assert rows["a"]["source_count"] == 3
    assert sorted(rows["a"]["source_ids"]) == sorted(ids_a)
    assert rows["a"]["source_id"] == ids_a[-1]  # the newest checked entry stands for the group
    assert rows["b"]["source_count"] == 1
    assert rows["b"]["source_ids"] == ids_b


def test_result_limit_counts_groups_not_entries(db):
    pid = _provider(db, "a")
    first, second = db.upsert_movie("First", 2024), db.upsert_movie("Second", 2024)
    _movie_entries(db, pid, first, "f", 5, day=2)
    _movie_entries(db, pid, second, "s", 1, day=1)

    report = db.list_language_unknowns(limit=2)

    assert [row["title"] for row in report["results"]] == ["First", "Second"]


def test_different_episodes_stay_on_separate_rows(db):
    pid = _provider(db, "a")
    series = db.upsert_series("Show", 2000)
    for number in (1, 2):
        episode = db.add_episode(series, 1, number, f"Ep {number}")
        for index in range(2):
            db.add_episode_source(episode, pid, f"{number}-{index}", "mkv")
    conn = db._connect()
    ids = [row["id"] for row in conn.execute("SELECT id FROM episode_sources").fetchall()]
    conn.close()
    for sid in ids:
        _unknown(db, "episode", sid, "2030-01-01T00:00:00Z")

    rows = db.list_language_unknowns()["results"]

    assert sorted((row["episode_number"], row["source_count"]) for row in rows) == [(1, 2), (2, 2)]


def test_members_are_the_pending_entries_of_that_group_only(db):
    a, b = _provider(db, "a"), _provider(db, "b")
    movie = db.upsert_movie("Repeated", 2024)
    ids = _movie_entries(db, a, movie, "a", 3)
    _movie_entries(db, b, movie, "b", 2)
    db.approve_language_probe_source("movie", ids[0], None)

    members = db.list_language_unknown_members("movie", ids[1])

    assert sorted(m["source_id"] for m in members) == sorted(ids[1:])
    assert {m["provider_stream_id"] for m in members} == {"a-1", "a-2"}
    assert all(m["container_extension"] == "mkv" for m in members)


def test_members_of_an_unknown_source_is_an_error(db):
    with pytest.raises(ValueError, match="not found"):
        db.list_language_unknown_members("movie", 999)


def test_confirming_a_group_clears_every_entry_and_keeps_the_sources(db, monkeypatch):
    pid = _provider(db, "a")
    movie = db.upsert_movie("Repeated", 2024)
    _movie_entries(db, pid, movie, "a", 3)
    row = db.list_language_unknowns()["results"][0]

    db.approve_language_probe_sources(_sources(row["source_ids"]), "EN")

    assert db.list_language_unknowns()["results"] == []
    conn = db._connect()
    assert conn.execute("SELECT COUNT(*) AS n FROM movie_sources").fetchone()["n"] == 3
    conn.close()


def test_bulk_retry_requeues_only_entries_still_waiting_for_review(db):
    pid = _provider(db, "a")
    movie = db.upsert_movie("Repeated", 2024)
    ids = _movie_entries(db, pid, movie, "a", 3)
    db.approve_language_probe_source("movie", ids[0], None)

    result = db.reset_language_probe_failures(_sources(ids))

    assert result == {"action": "retry_queued", "count": 2}
    conn = db._connect()
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, language_probed_at, language_probe_decision FROM movie_sources").fetchall()}
    conn.close()
    assert rows[ids[0]]["language_probe_decision"] == "approved"
    assert rows[ids[0]]["language_probed_at"] is not None
    assert rows[ids[1]]["language_probed_at"] is None and rows[ids[2]]["language_probed_at"] is None


def test_bulk_retry_rejects_bad_input(db):
    with pytest.raises(ValueError, match="1 and 3000 sources"):
        db.reset_language_probe_failures([])
    with pytest.raises(ValueError, match="movie or episode"):
        db.reset_language_probe_failures([{"kind": "series", "source_id": 1}])

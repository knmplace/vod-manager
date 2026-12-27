"""Quarantine review: true counts, large batches, provider filter and bulk delete."""

import pytest


def _movie(db, provider_id, stream_id, name):
    db.bulk_import_movies(provider_id, [{
        "name": name, "year": 2026, "provider_stream_id": stream_id,
        "container_extension": "mp4", "provider_category_name": "Movies",
    }])
    return db.list_movie_sources(db.get_movie_by_name_year(name, 2026)["id"])[0]


def _fail(db, source, times):
    for _ in range(times):
        db.record_language_probe_failure("movie", source["id"], "HTTP 404")


def _setup(db):
    a = db.upsert_provider("Provider A", "http://a.invalid", "u", "p")
    b = db.upsert_provider("Provider B", "http://b.invalid", "u", "p")
    quarantined = [_movie(db, a, f"q{i}", f"Dead {i}") for i in range(3)]
    other = _movie(db, b, "other", "Other Dead")
    deferred = _movie(db, a, "once", "Failed Once")
    for source in quarantined + [other]:
        _fail(db, source, 2)
    _fail(db, deferred, 1)
    return quarantined, other, deferred


def test_counts_are_complete_even_when_the_list_is_limited(db):
    _setup(db)
    assert db.count_language_probe_errors() == {
        "Provider A": {"quarantined": 3, "deferred": 1},
        "Provider B": {"quarantined": 1, "deferred": 0},
    }


def test_limit_and_provider_filter_apply_per_section(db):
    _setup(db)
    assert len(db.list_language_probe_errors(2, quarantined=True)) == 2
    assert [r["title"] for r in db.list_language_probe_errors(10, quarantined=False)] == ["Failed Once"]
    rows = db.list_language_probe_errors(10, providers=["Provider B"], quarantined=True)
    assert [r["title"] for r in rows] == ["Other Dead"]


def test_bulk_delete_removes_errored_sources_only(db):
    quarantined, other, deferred = _setup(db)
    healthy = _movie(db, other["provider_id"], "fine", "Healthy")
    targets = [{"kind": "movie", "source_id": s["id"]} for s in quarantined + [deferred, healthy]]

    assert db.delete_language_probe_sources(targets) == {"action": "deleted", "count": 4}
    assert db.get_movie_by_name_year("Dead 0", 2026) is None
    assert db.get_movie_by_name_year("Healthy", 2026) is not None
    assert db.get_movie_by_name_year("Other Dead", 2026) is not None


def test_bulk_delete_removes_episode_and_emptied_series(db):
    provider = db.upsert_provider("Provider A", "http://a.invalid", "u", "p")
    series_id = db.upsert_series("Gone Show", 2026)
    episode_id = db.add_episode(series_id, 1, 1, "Pilot")
    source_id = db.add_episode_source(episode_id, provider, "e1", "mp4")
    for _ in range(2):
        db.record_language_probe_failure("episode", source_id, "HTTP 404")

    assert db.delete_language_probe_sources([{"kind": "episode", "source_id": source_id}])["count"] == 1
    assert db.count_language_probe_errors() == {}
    assert db.get_series(series_id) is None


def test_bulk_delete_rejects_empty_and_oversized_batches(db):
    with pytest.raises(ValueError):
        db.delete_language_probe_sources([])
    with pytest.raises(ValueError):
        db.delete_language_probe_sources([{"kind": "movie", "source_id": i} for i in range(1, 10_002)])

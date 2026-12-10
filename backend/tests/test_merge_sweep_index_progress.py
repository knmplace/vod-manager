"""The post-import duplicate sweep reuses one title/year index and reports progress."""

import asyncio

import vod_importer


def _movie(stream_id, name, year=2020, tmdb_id=None):
    return {
        "name": name, "year": year, "provider_stream_id": stream_id,
        "container_extension": "mp4", "tmdb_id": tmdb_id,
    }


def _seed(db):
    provider_id = db.upsert_provider("P", "http://example.invalid", "user", "pass")
    db.bulk_import_movies(provider_id, [
        _movie("1", "Alpha", tmdb_id="101"),
        _movie("2", "ALPHA."),
        _movie("3", "Beta", tmdb_id="202"),
        _movie("4", "Gamma", year=2019),
    ])
    return {m["name"]: m["id"] for m in db.list_movies(limit=50)}


def test_batch_merges_same_name_year_card_without_scanning_the_year_per_movie(db, monkeypatch):
    ids = _seed(db)
    calls = []
    real_key = db._dedup_name_key
    monkeypatch.setattr(db, "_dedup_name_key", lambda name: calls.append(name) or real_key(name))

    events = db.auto_merge_movies_by_tmdb_batch([ids["Alpha"], ids["Beta"]])

    assert [e["detail"]["match_type"] for e in events] == ["name_year_missing_tmdb"]
    assert db.get_movie(ids["ALPHA."]) is None
    # One pass over the catalog plus a few checks per movie, not one pass per movie.
    assert calls.count("Gamma") == 1


def test_batch_reports_progress(db):
    ids = _seed(db)
    seen = []
    db.auto_merge_movies_by_tmdb_batch(
        [ids["Alpha"], ids["Beta"]], on_progress=lambda done, total: seen.append((done, total)),
    )
    assert seen == [(0, 2), (1, 2), (2, 2)]


def test_collision_sweep_reports_progress(db):
    ids = _seed(db)
    seen = []
    db.auto_merge_movie_tmdb_collisions(
        {ids["Alpha"], ids["Beta"]}, on_progress=lambda done, total: seen.append((done, total)),
    )
    assert seen[-1] == (2, 2)


def test_tmdb_job_progress_shows_the_merge_stage(db, monkeypatch):
    _seed(db)

    async def fake_payload(movie_id, tmdb_id, **_):
        return {"movie_id": movie_id, "fields": {"genre": "Drama"}, "source_id": None, "bitrate": None}

    phases = []
    real_batch = db.auto_merge_movies_by_tmdb_batch

    def spy(movie_ids, *args, on_progress=None, **kwargs):
        def record(done, total):
            on_progress(done, total)
            progress = vod_importer.get_tmdb_enrich_progress()
            phases.append((progress["running"], progress["phase"], progress["done"], progress["total"]))
        return real_batch(movie_ids, *args, on_progress=record, **kwargs)

    monkeypatch.setattr(vod_importer, "_tmdb_movie_enrichment_payload", fake_payload)
    monkeypatch.setattr(vod_importer.vod_db, "auto_merge_movies_by_tmdb_batch", spy)
    asyncio.run(vod_importer.bulk_enrich_tmdb_movies(concurrency=1))

    assert (True, "merging", 2, 2) in phases
    assert vod_importer.get_tmdb_enrich_progress()["running"] is False

"""Every import gets enriched, the TMDB backlog drains, and long steps report progress."""

import asyncio

import tmdb_sync
import vod_importer


def _reset(monkeypatch):
    monkeypatch.setattr(vod_importer, "_POST_IMPORT_ENRICH_TASK", None)
    monkeypatch.setattr(vod_importer, "_BACKGROUND_TMDB_TASK", None)
    monkeypatch.setattr(vod_importer, "_PENDING_POST_IMPORT", [])


def _movie(number):
    return {
        "name": f"Film {number}", "year": 2020, "provider_stream_id": f"m{number}",
        "container_extension": "mp4", "tmdb_id": str(100 + number),
    }


def test_import_finishing_during_enrichment_gets_its_own_pass(db, monkeypatch):
    _reset(monkeypatch)
    passes = []

    async def fake_locked(**kwargs):
        passes.append(kwargs["changed_movie_ids"])
        await asyncio.sleep(0.05)

    monkeypatch.setattr(vod_importer, "_post_import_enrichment_locked", fake_locked)

    async def run():
        assert vod_importer.schedule_post_import_enrichment(track_catalog_workflow=False, changed_movie_ids={1})
        await asyncio.sleep(0)
        assert not vod_importer.schedule_post_import_enrichment(track_catalog_workflow=False, changed_movie_ids={2})
        assert not vod_importer.schedule_post_import_enrichment(track_catalog_workflow=False, changed_movie_ids={3})
        await vod_importer._POST_IMPORT_ENRICH_TASK

    asyncio.run(run())

    assert passes == [{1}, {2}, {3}]


def test_unscoped_request_during_enrichment_is_not_queued(db, monkeypatch):
    _reset(monkeypatch)
    passes = []

    async def fake_locked(**kwargs):
        passes.append(1)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(vod_importer, "_post_import_enrichment_locked", fake_locked)

    async def run():
        vod_importer.schedule_post_import_enrichment(track_catalog_workflow=False)
        await asyncio.sleep(0)
        vod_importer.schedule_post_import_enrichment(track_catalog_workflow=False)
        await vod_importer._POST_IMPORT_ENRICH_TASK

    asyncio.run(run())

    assert passes == [1]


def test_background_pass_works_through_the_whole_backlog(db, monkeypatch):
    _reset(monkeypatch)
    provider_id = db.upsert_provider("P", "http://example.invalid", "user", "pass")
    db.bulk_import_movies(provider_id, [_movie(n) for n in range(5)])
    for n in range(3):
        db.upsert_series(f"Show {n}", 2020, tmdb_id=str(500 + n))
    monkeypatch.setattr(vod_importer, "_TMDB_BACKGROUND_BATCH", 2)
    monkeypatch.setattr(vod_importer, "_TMDB_BACKGROUND_DELAY_SECONDS", 0)
    asked = []

    async def payload(movie_id, tmdb_id, **_):
        asked.append(movie_id)
        # The first title keeps failing; the ones behind it must still be done.
        if len(asked) == 1:
            return None
        return {"movie_id": movie_id, "fields": {"genre": "Drama"}, "source_id": None, "bitrate": None}

    async def tv(tmdb_id):
        return {"name": f"Show {tmdb_id}", "content_rating": None, "year": 2020}

    monkeypatch.setattr(vod_importer, "_tmdb_movie_enrichment_payload", payload)
    monkeypatch.setattr(tmdb_sync, "get_tv_full_details", tv)
    asyncio.run(vod_importer._background_tmdb_enrichment())

    assert len(asked) == 5
    assert db.count_movies_pending_tmdb_enrichment() == 1
    assert db.count_series_pending_tmdb_metadata_enrichment() == 0


def test_series_lookups_report_progress(db, monkeypatch):
    db.upsert_series("Show", 2020, tmdb_id="500")
    seen = []

    async def tv(tmdb_id):
        progress = vod_importer.get_tmdb_enrich_progress()
        seen.append((progress["running"], progress["phase"], progress["total"]))
        return {"name": "Show", "content_rating": None, "year": 2020}

    monkeypatch.setattr(tmdb_sync, "get_tv_full_details", tv)
    asyncio.run(vod_importer.bulk_enrich_tmdb_series_metadata(concurrency=1))

    assert seen == [(True, "lookup_series", 1)]
    assert vod_importer.get_tmdb_enrich_progress()["running"] is False


def test_catch_up_merge_reports_progress(db, monkeypatch):
    _reset(monkeypatch)
    provider_id = db.upsert_provider("P", "http://example.invalid", "user", "pass")
    db.bulk_import_movies(provider_id, [_movie(1)])
    phases = []

    async def fake_enrich_movie(movie_id, *, force=False, skip_auto_merge=False, skip_write=False):
        return {"movie_id": movie_id, "fields": {"genre": "Drama"}, "source_id": None, "bitrate": None}

    def spy(movie_ids, should_stop=None, on_progress=None):
        on_progress(0, len(movie_ids))
        progress = vod_importer.get_tmdb_enrich_progress()
        phases.append((progress["running"], progress["phase"], progress["total"]))
        return []

    monkeypatch.setattr(vod_importer, "enrich_movie", fake_enrich_movie)
    monkeypatch.setattr(vod_importer.vod_db, "auto_merge_movies_by_tmdb_batch", spy)
    asyncio.run(vod_importer.bulk_enrich_all(pending_only=True))

    assert phases == [(True, "merging", 1), (True, "checking", 1)]
    assert vod_importer.get_tmdb_enrich_progress()["running"] is False


def test_catch_up_runs_while_the_background_pass_is_between_batches(db, monkeypatch):
    _reset(monkeypatch)
    ran = []

    async def inner(*args):
        ran.append(1)

    monkeypatch.setattr(vod_importer, "_bulk_enrich_all_inner", inner)

    async def run():
        background = asyncio.create_task(asyncio.sleep(1))
        vod_importer._BACKGROUND_TMDB_TASK = background
        await vod_importer.bulk_enrich_all(pending_only=True)
        background.cancel()

    asyncio.run(run())

    assert ran == [1]

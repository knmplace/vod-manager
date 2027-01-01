"""A stream id must keep serving the same file (clients cache its size and first/last
bytes), and English-labelled sources rank above Spanish-labelled ones."""
import asyncio

import httpx
import pytest

import vod_db
import xc_server


def _provider(db, name, priority):
    pid = db.upsert_provider(name, f"http://{name}.invalid", "u", "p")
    db.set_provider_priority(pid, priority)
    return pid


def _source(db, mid, pid, sid, raw_name, language="EN", last_seen="1000"):
    db.add_movie_source(mid, pid, sid)
    conn = db._connect()
    with conn:
        conn.execute("UPDATE movie_sources SET raw_name=?, language=?, last_seen_at=? "
                     "WHERE movie_id=? AND provider_stream_id=?", (raw_name, language, last_seen, mid, sid))
    conn.close()


def _names(db, mid):
    return [s["provider_name"] for s in db.list_movie_sources_for_streaming(mid)]


@pytest.mark.parametrize("mode", ["provider", "quality", "quality_then_provider", "provider_then_quality"])
def test_english_language_ranks_above_spanish(db, monkeypatch, mode):
    monkeypatch.setattr(vod_db, "get_stream_priority_mode", lambda: mode)
    mid = db.upsert_movie("Lang Movie", 2020)
    _source(db, mid, _provider(db, "spanish", 9), "1", "Lang Movie", language="ES", last_seen="2000")
    _source(db, mid, _provider(db, "english", 1), "2", "Lang Movie", language="EN", last_seen="1000")
    assert _names(db, mid) == ["english", "spanish"]


def test_spanish_labelled_name_ranks_below_english_labelled(db):
    mid = db.upsert_movie("Sky High", 2020)
    _source(db, mid, _provider(db, "a", 7), "1", "ES - Hasta el cielo (2020)", last_seen="2000")
    _source(db, mid, _provider(db, "b", 7), "2", "EN - Sky High  (2020)", last_seen="1000")
    assert _names(db, mid) == ["b", "a"]


# ── Same file per stream id ──────────────────────────────────────────────────

class _Request:
    def __init__(self, rng="bytes=0-9"):
        self.headers = {"range": rng} if rng else {}
        self.client = None

    async def is_disconnected(self):
        return False


@pytest.fixture()
def upstream(monkeypatch):
    """host -> (status, total size). Replaces the provider HTTP connection."""
    files = {}

    def handler(request):
        status, total = files[request.url.host.split(".")[0]]
        if status >= 400:
            return httpx.Response(status)
        return httpx.Response(206, headers={"content-range": f"bytes 0-9/{total}"}, content=b"x" * 10)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(xc_server.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return files


def _play(db, mid, request=None, sources=None, **kw):
    """Returns (status, content-range) and drains the body so capacity is released."""
    async def run():
        resp = await xc_server._proxy_vod_stream(
            "movie", "u", sources or db.list_movie_sources_for_streaming(mid),
            request or _Request(), title="t", movie_id=mid, **kw)
        body = getattr(resp, "body_iterator", None)
        if body is not None:
            async for _ in body:
                pass
        return resp.status_code, resp.headers.get("content-range")
    return asyncio.run(run())


def _two_source_movie(db):
    mid = db.upsert_movie("Pin Movie", 2020)
    _source(db, mid, _provider(db, "one", 9), "1", "Pin Movie")
    _source(db, mid, _provider(db, "two", 1), "2", "Pin Movie")
    return mid


def test_same_source_kept_when_ranking_changes(db, upstream):
    mid = _two_source_movie(db)
    upstream.update(one=(206, 100), two=(206, 200))
    assert _play(db, mid) == (206, "bytes 0-9/100")
    other = [s for s in db.list_movie_sources_for_streaming(mid) if s["provider_name"] == "two"][0]
    db.set_provider_priority(other["provider_id"], 50)
    assert _play(db, mid) == (206, "bytes 0-9/100")


def test_failover_refuses_a_different_size(db, upstream):
    mid = _two_source_movie(db)
    upstream.update(one=(206, 100), two=(206, 200))
    _play(db, mid)
    upstream.update(one=(503, 0))
    status, _ = _play(db, mid)
    assert status == 502
    # the refused source is not marked as failing
    two = [s for s in db.list_movie_sources_for_streaming(mid) if s["provider_name"] == "two"][0]
    assert two["consecutive_failures"] == 0


def test_failover_accepts_the_same_size_and_keeps_the_original_pin(db, upstream):
    mid = _two_source_movie(db)
    upstream.update(one=(206, 100), two=(206, 100))
    _play(db, mid)
    upstream.update(one=(503, 0))
    assert _play(db, mid) == (206, "bytes 0-9/100")
    upstream.update(one=(206, 100))
    assert db.get_stream_pin("movie", mid)["source_id"] == db.list_movie_sources_for_streaming(mid)[0]["source_id"]


def test_pin_released_once_the_source_is_failing(db, upstream):
    mid = _two_source_movie(db)
    upstream.update(one=(206, 100), two=(206, 200))
    _play(db, mid)
    upstream.update(one=(503, 0))
    for _ in range(vod_db._FAILING_SOURCE_THRESHOLD):
        _play(db, mid)
    assert _play(db, mid) == (206, "bytes 0-9/200")


def test_pin_released_for_a_better_language(db, upstream):
    mid = db.upsert_movie("Pin Lang", 2020)
    _source(db, mid, _provider(db, "one", 9), "1", "ES - Hola")
    upstream.update(one=(206, 100), two=(206, 200))
    _play(db, mid)
    _source(db, mid, _provider(db, "two", 1), "2", "EN - Hello")
    assert _play(db, mid) == (206, "bytes 0-9/200")


def test_forced_source_preview_neither_uses_nor_changes_the_pin(db, upstream):
    mid = _two_source_movie(db)
    upstream.update(one=(206, 100), two=(206, 200))
    _play(db, mid)
    before = db.get_stream_pin("movie", mid)
    forced = [s for s in db.list_movie_sources_for_streaming(mid) if s["provider_name"] == "two"]
    assert _play(db, mid, sources=forced, pin_file=False) == (206, "bytes 0-9/200")
    assert db.get_stream_pin("movie", mid) == before

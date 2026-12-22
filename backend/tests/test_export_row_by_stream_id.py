# The single-title lookup behind every /movie/... stream request must give the same answer as the full export, with the best-source ranking
# limited to that one movie (it used to rank every source in the catalogue first: seconds per request).


def _two_movies(db):
    en = db.upsert_provider("prov_en", "http://example.com", "user", "pass", priority=0)
    nl = db.upsert_provider("prov_nl", "http://example.com", "user", "pass", priority=10)
    for name, sid in (("Alpha Film", "a-en"), ("Beta Film", "b-en")):
        db.bulk_import_movies(en, [{"name": name, "year": 2020, "provider_stream_id": sid, "container_extension": "mp4",
                                    "provider_category_name": "Drama", "auto_archive": False, "raw_name": name}])
    db.bulk_import_movies(nl, [{"name": "Alpha Film", "year": 2020, "provider_stream_id": "a-nl", "container_extension": "mp4",
                                "provider_category_name": "Drama", "auto_archive": False, "raw_name": "NL - Alpha Film"}])
    cat = db.upsert_category("Drama Movies", "movie")
    ids = {}
    for name in ("Alpha Film", "Beta Film"):
        m = db.get_movie_by_name_year(name, 2020)
        db.place_movie_in_category(m["id"], cat)
        ids[name] = m["id"]
    return ids


def test_row_by_stream_id_matches_the_full_export(db):
    ids = _two_movies(db)
    for r in db.get_movie_export_rows():
        one = db.get_movie_export_row_by_stream_id(r["export_stream_id"])
        assert one is not None
        assert one["movie_id"] == r["movie_id"]
        assert one["provider_stream_id"] == r["provider_stream_id"]
    assert {r["movie_id"] for r in db.get_movie_export_rows()} == set(ids.values())


def test_unknown_stream_id_gives_none(db):
    _two_movies(db)
    assert db.get_movie_export_row_by_stream_id(987654321) is None


def test_best_source_cte_can_be_limited_to_one_movie(db):
    assert "ms.movie_id = 7" in db._best_source_cte(7)
    assert "ms.movie_id =" not in db._best_source_cte()

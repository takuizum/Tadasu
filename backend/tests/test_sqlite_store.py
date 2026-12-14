from app.db.sqlite_store import PaperMeta, SqliteStore, build_fts_query


def make_store() -> SqliteStore:
    store = SqliteStore(":memory:", embedding_dim=4)
    store.upsert_paper(
        PaperMeta(path="/a.pdf", title="Paper A", citation_key="a2020"),
        [(1, "Transformers use self-attention to model sequences."), (2, "深層学習の進展について")],
    )
    store.upsert_paper(
        PaperMeta(path="/b.pdf", title="Paper B", citation_key="b2021"),
        [(1, "Convolutional networks dominate image tasks; attention is rare.")],
    )
    return store


def test_fts_english_and_japanese():
    store = make_store()
    hits = store.search_fts("self-attention transformers")
    assert hits and hits[0].citation_key == "a2020"
    assert store.search_fts("深層学習")[0].page == 2


def test_citation_key_filter():
    store = make_store()
    hits = store.search_fts("attention", citation_key="b2021")
    assert [h.citation_key for h in hits] == ["b2021"]


def test_upsert_replaces_chunks():
    store = make_store()
    store.upsert_paper(PaperMeta(path="/a.pdf", title="Paper A v2"), [(1, "entirely new content")])
    assert store.search_fts("Transformers") == []
    assert store.search_fts("entirely new")[0].title == "Paper A v2"


def test_vec_search_when_available():
    store = make_store()
    if not store.vec_enabled:
        return
    store.set_embedding(1, [1.0, 0.0, 0.0, 0.0])
    store.set_embedding(3, [0.0, 1.0, 0.0, 0.0])
    assert store.search_vec([0.9, 0.1, 0.0, 0.0], limit=1)[0].chunk_id == 1


def test_build_fts_query_escapes_and_skips_short():
    assert build_fts_query('a "quoted" ok') == '"quoted"'
    assert build_fts_query("ab") == ""

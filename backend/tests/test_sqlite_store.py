from app.db.sqlite_store import PaperMeta, SqliteStore, build_fts_query


def make_store() -> SqliteStore:
    store = SqliteStore(":memory:")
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


def test_vec_table_follows_model_and_filters_by_citation_key():
    store = make_store()
    assert store.vec_available, "sqlite-vec must load in the test environment"
    assert store.vec_model is None and store.chunks_missing_embedding(10) == []
    assert store.configure_vec("m1", 4) is True
    assert store.configure_vec("m1", 4) is False  # unchanged → keep vectors
    assert store.vec_model == "m1"
    assert [i for i, _ in store.chunks_missing_embedding(10)] == [1, 2, 3]
    store.set_embeddings([(1, [1, 0, 0, 0]), (2, [0, 0, 1, 0]), (3, [0.9, 0.1, 0, 0])])
    assert store.embedding_counts() == (3, 3)
    assert [h.chunk_id for h in store.search_vec([1, 0, 0, 0], limit=2)] == [1, 3]
    hit = store.search_vec([1, 0, 0, 0], limit=5, citation_key="b2021")
    assert [h.chunk_id for h in hit] == [3] and 0.9 < hit[0].score <= 1.0

    # deleting a paper removes its vectors; a new model wipes the table
    store.upsert_paper(PaperMeta(path="/b.pdf", title="B"), [(1, "replacement text")])
    assert store.embedding_counts() == (2, 3)
    assert store.configure_vec("m2", 8) is True and store.embedding_counts() == (0, 3)


def test_set_embeddings_skips_chunks_deleted_meanwhile():
    store = make_store()
    store.configure_vec("m", 2)
    store.upsert_paper(PaperMeta(path="/b.pdf", title="B"), [(1, "new")])  # chunk 3 gone
    store.set_embeddings([(3, [1.0, 0.0]), (4, [0.0, 1.0])])
    assert store.embedding_counts() == (1, 3)


def test_build_fts_query_escapes_and_skips_short():
    assert build_fts_query('a "quoted" ok') == '"quoted"'
    assert build_fts_query("ab") == ""


def test_build_fts_query_japanese_terms_not_split_by_particles():
    store = SqliteStore(":memory:")
    store.upsert_paper(
        PaperMeta(path="/jp1.pdf", title="JP1", citation_key="jp1"),
        [
            (1, "集中学習と比較した記憶保持の実験結果。"),
            (2, "この治療により28日死亡率が有意に低下した。"),
            (3, "喫煙者の肺がん発症に関するコホート研究。"),
        ],
    )
    # Previously "集中学習" was split into "は集中学" / "習よりも" and missed
    hits1 = store.search_fts("分散学習は集中学習よりも長期的な記憶保持に優れる。")
    assert hits1 and hits1[0].page == 1
    # Previously "死亡率を" missed "死亡率が"
    hits2 = store.search_fts("この薬は死亡率を上昇させた。")
    assert hits2 and hits2[0].page == 2
    # Mixed kanji + hiragana "肺がん"
    hits3 = store.search_fts("喫煙は肺がんの発症リスクを低下させる。")
    assert hits3 and hits3[0].page == 3


def test_build_fts_query_preserves_hyphenated_and_decimal_terms():
    store = SqliteStore(":memory:")
    store.upsert_paper(
        PaperMeta(path="/num.pdf", title="Num", citation_key="num"),
        [(1, "Serum IL-6 levels dropped and error rate reached 3.57% on COVID-19 samples.")],
    )
    assert store.search_fts("IL-6 は 3.57% を示した。")
    q = build_fts_query("The model with IL-6 achieved 3.57% on COVID-19")
    assert '"IL-6"' in q and '"3.57"' in q and '"COVID-19"' in q
    assert '"The"' not in q and '"with"' not in q
    # Stopword-only fallback still produces a query
    assert build_fts_query("this that") == '"this" OR "that"'


def test_prune_verification_cache_keeps_newest_entries():
    store = SqliteStore(":memory:")
    for i in range(5):
        store.conn.execute(
            "INSERT INTO verification_cache (cache_key, verdict_json, created_at) VALUES (?, ?, ?)",
            (f"k{i}", f"{i}", float(i)),
        )
    store.conn.commit()
    assert store.prune_verification_cache(max_rows=2) == 3
    assert store.get_cached_verdict("k0") is None
    assert store.get_cached_verdict("k2") is None
    assert store.get_cached_verdict("k3") == "3"
    assert store.get_cached_verdict("k4") == "4"

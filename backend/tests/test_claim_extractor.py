import pytest

from app.schemas import Segment
from app.services.claim_extractor import (
    MAX_CONTEXT_CHARS,
    extract_citation_keys,
    extract_claims,
    previous_sentence,
    split_sentences,
)


def test_split_japanese_and_english():
    text = "地球は太陽の周りを回る。月は地球の衛星である。 The sky is blue. It rains."
    sentences = [text[s:e] for s, e in split_sentences(text)]
    assert sentences == [
        "地球は太陽の周りを回る。",
        "月は地球の衛星である。",
        "The sky is blue.",
        "It rains.",
    ]


def test_decimal_point_is_not_a_boundary():
    text = "The value was 3.14 in the trial."
    assert [text[s:e] for s, e in split_sentences(text)] == [text]


def test_citation_keys_pandoc_and_latex():
    assert extract_citation_keys("Foo [@smith2023; @doe2020, p. 3].") == ["smith2023", "doe2020"]
    assert extract_citation_keys(r"Bar \citep[see][]{lee2019,kim2021}.") == ["lee2019", "kim2021"]
    assert extract_citation_keys("email me@example.com") == []
    assert extract_citation_keys("x [@1]。") == ["1"]
    # Without brackets
    assert extract_citation_keys("@Mori2018-abは衝突を調べた。") == ["Mori2018-ab"]
    assert extract_citation_keys("As @lee2019 and [@kim2021] show.") == ["kim2021", "lee2019"]
    assert extract_citation_keys("Python の @property や https://x.jp/@user1 は引用ではない") == []


def test_a_citation_belongs_to_one_sentence():
    def cited(text):
        return [c.citation_keys for c in extract_claims(Segment(hash="h", text=text))]

    one, two = "水は100度で沸騰するとされる", "気圧が低いと沸点は下がる"
    assert cited(f"{one} [@a1]。{two}。") == [["a1"], []]  # the end, as recommended
    assert cited(f"[@a1] {one}。{two}。") == [["a1"], []]  # the start
    assert cited(f"{one}。{two}。[@b1]") == [[], ["b1"]]  # after the last period
    assert cited(f"{one}。{two}。 \\cite{{b1}}。\n{one}。") == [[], ["b1"], []]
    assert cited(f"{one}。[@b1] {two}。") == [[], ["b1"]]  # between two: the second


def test_extract_claims_offsets_and_filters():
    text = "# 見出し\n深層学習は2012年に大きく進展した [@krizhevsky2012]。短い。"
    seg = Segment(hash="h1", text=text)
    claims = extract_claims(seg)
    assert len(claims) == 1
    c = claims[0]
    assert seg.text[c.start : c.end] == c.text
    assert c.citation_keys == ["krizhevsky2012"]
    assert c.id == f"h1:{c.start}"


def texts(text: str) -> list[str]:
    claims = extract_claims(Segment(hash="h", text=text))
    assert all(text[c.start : c.end] == c.text for c in claims)
    return [c.text for c in claims]


def test_abbreviations_do_not_end_a_sentence():
    text = "Smith et al. (2017) reported a gain, i.e. a small one. As in Fig. 3, it grew."
    assert texts(text) == [
        "Smith et al. (2017) reported a gain, i.e. a small one.",
        "As in Fig. 3, it grew.",
    ]
    assert texts("This agrees with Jones et al. The model was better.") == [
        "This agrees with Jones et al.",
        "The model was better.",
    ]
    assert texts("They gave everyone vitamin D. The risk did not change.")[1:] == [
        "The risk did not change."
    ]


@pytest.mark.parametrize(
    "text",
    [
        "| BERT | 110M | 78.6 | 12 |",
        r"BERT & 110M & 78.6 \\",
        r"$$ y = \sigma(Wx + b) + \epsilon $$",
        "$$\ny = Wx + b + c + d\n$$",
        "\\begin{align}\na &= b + c + d + e\n\\end{align}",
        "  title = {Attention is all you need},",
        "![モデルの全体構成を示した図](fig.png)",
        "```py\nx = compute_everything(1)\n```",
        "https://example.com/very/long/path",
        "なぜこの差が生じるのだろうか。",
        "Why does this difference appear?",
        "この点の検証は今後の課題である。",
        "本研究では、3つの手法を比較する。",
        "次章では、実験の設定について述べる。",
        "図2に主な結果の一覧を示す。",
        "In this paper, we propose a new method.",
    ],
)
def test_text_without_a_claim_is_not_checked(text):
    assert texts(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "本研究の結果、介入群の死亡率は低下した。",  # a finding, not a plan
        "本稿では、精度が95%に達する手法を提案する。",
        "先行研究では3つの手法を比較する方法が提案された。",
        "本稿は Smith の整理 [@smith2020] に従って手法を比較する。",  # cites: can be checked
        "学習率はウォームアップの後に下げるのがよい。",
        "2016年は観測史上最も暑い年だった。",
        "効果は確かであり、ほかの研究とも一致する。",
        "p = 0.03 で、群間の差は有意だった。",
    ],
)
def test_claims_are_not_dropped_by_the_filter(text):
    assert texts(text) == [text]


def test_list_and_quote_markers_are_left_out_of_the_claim():
    text = "- 喫煙は肺がんのリスクを高める。\n2. 運動は糖尿病のリスクを下げる。\n"
    text += "> 睡眠は記憶の定着を助ける。"
    assert texts(text) == [
        "喫煙は肺がんのリスクを高める。",
        "運動は糖尿病のリスクを下げる。",
        "睡眠は記憶の定着を助ける。",
    ]
    assert texts("\\begin{itemize}\n\\item 喫煙は肺がんのリスクを高める。\n\\end{itemize}") == [
        "喫煙は肺がんのリスクを高める。"
    ]


def test_code_with_blank_lines_does_not_hide_the_text_around_it():
    # The blank line splits the fences into two segments
    assert texts("設定は次のコードのとおりである。\n```py\nx = compute_all(1)") == [
        "設定は次のコードのとおりである。"
    ]
    assert texts("y = compute_more(2)\n```\n喫煙は肺がんのリスクを高める。") == [
        "喫煙は肺がんのリスクを高める。"
    ]


def context_of(segment: Segment, index: int = -1) -> str | None:
    return previous_sentence(extract_claims(segment)[index], segment.context or segment.text)


def test_context_is_the_one_sentence_before():
    text = "BERT を使った。ResNet は画像認識に使われる。この手法は残差接続を用いる。"
    assert context_of(Segment(hash="h", text=text)) == "ResNet は画像認識に使われる。"
    assert context_of(Segment(hash="h", text=text), 0) is None
    span = Segment(hash="m", text="この手法は残差接続", forced=True, context=text)
    assert context_of(span) == "ResNet は画像認識に使われる。"
    assert context_of(Segment(hash="m", text="この手法は残差接続", forced=True)) is None
    long = "あ" * 5000 + "。この手法は残差接続を用いる。"
    assert len(context_of(Segment(hash="h", text=long))) == MAX_CONTEXT_CHARS


def test_section_citations_go_to_uncited_sentences_and_selected_spans():
    text = "水は100度で沸騰する。氷は0度で融ける [@b2]。"
    claims = extract_claims(Segment(hash="h", text=text, scope="[@a1; @c3]"))
    assert [(c.citation_keys, c.section_citation) for c in claims] == [
        (["a1", "c3"], True),
        (["b2"], False),
    ]
    [forced] = extract_claims(Segment(hash="m", text=text[:12], forced=True, scope="[@a1]"))
    assert forced.citation_keys == ["a1"] and forced.section_citation
    # Nothing that reads as a citation: no change
    [plain, _] = extract_claims(Segment(hash="h", text=text, scope="参考文献"))
    assert plain.citation_keys == [] and not plain.section_citation


def test_soft_wrapped_sentence_stays_single_claim_with_citation():
    jp = "Transformer は再帰構造を使わず、\n注意機構だけで系列を処理する [@Vaswani2017]。"
    claims = extract_claims(Segment(hash="h", text=jp))
    assert len(claims) == 1
    assert jp[claims[0].start : claims[0].end] == jp
    assert claims[0].citation_keys == ["Vaswani2017"]

    en = "The Transformer relies solely on\nattention mechanisms [@Vaswani2017]. Next sentence."
    en_claims = extract_claims(Segment(hash="h", text=en))
    assert len(en_claims) == 2
    assert en_claims[0].citation_keys == ["Vaswani2017"]

    # Wrapped list item stays one claim, separate list items stay separate
    bullets = "- 喫煙は肺がんの発症リスクを\n  高める。\n- 運動は糖尿病のリスクを下げる。"
    assert texts(bullets) == [
        "喫煙は肺がんの発症リスクを\n  高める。",
        "運動は糖尿病のリスクを下げる。",
    ]

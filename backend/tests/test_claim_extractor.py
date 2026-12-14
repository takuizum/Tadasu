from app.schemas import Segment
from app.services.claim_extractor import extract_citation_keys, extract_claims, split_sentences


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


def test_extract_claims_offsets_and_filters():
    text = "# 見出し\n深層学習は2012年に大きく進展した [@krizhevsky2012]。短い。"
    seg = Segment(hash="h1", text=text)
    claims = extract_claims(seg)
    assert len(claims) == 1
    c = claims[0]
    assert seg.text[c.start : c.end] == c.text
    assert c.citation_keys == ["krizhevsky2012"]
    assert c.id == f"h1:{c.start}"

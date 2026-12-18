from pathlib import Path

from app.services.bibtex import BibEntry, clean_latex, parse_bibtex
from app.services.paper_matcher import PaperLibrary, normalize

BIB = r"""
@comment{ jabref-meta: whatever }
@string{ jml = "Journal of ML" }

@ARTICLE{Vaswani2017-ab,
  title     = "Attention is all you need",
  author    = "Vaswani, Ashish and Shazeer, Noam",
  journal   = jml,
  year      =  2017,
  month     =  jun,
  file      = "All Papers/V/Vaswani et al. 2017 - Attention is all you need.pdf"
}

@INPROCEEDINGS{Devlin2019-xy,
  title     = "{BERT}: Pre-training of Deep Bidirectional Transformers for
               Language Understanding",
  author    = "Devlin, Jacob and Chang, {Ming-Wei}",
  booktitle = "Proc. " # "NAACL",
  year      =  2019
}

@article{broken
  title = {no comma after key}
}

@article{Tanaka2021-jp,
  title  = {深層学習による{日本語}文書分類},
  author = {田中 太郎},
  year   = {2021},
  file   = {:Papers/tanaka.pdf:PDF}
}
"""


def entries() -> dict[str, BibEntry]:
    return {e.key: e for e in parse_bibtex(BIB)}


def test_parses_fields_values_and_skips_special_blocks():
    es = entries()
    assert set(es) == {"Vaswani2017-ab", "Devlin2019-xy", "Tanaka2021-jp"}
    v = es["Vaswani2017-ab"]
    assert v.entry_type == "article" and v.year == 2017 and v.fields["month"] == "6"
    assert v.files == ["All Papers/V/Vaswani et al. 2017 - Attention is all you need.pdf"]
    d = es["Devlin2019-xy"]
    assert (
        d.title
        == "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding"
    )
    assert d.fields["booktitle"] == "Proc. NAACL"
    assert d.authors == "Devlin, Jacob and Chang, Ming-Wei"
    t = es["Tanaka2021-jp"]
    assert t.title == "深層学習による日本語文書分類" and t.files == ["Papers/tanaka.pdf"]


def test_file_field_keeps_colons_in_plain_paths():
    e = parse_bibtex('@article{k, file = "All Papers/B/Smith 2020 - BERT: x.pdf;other.pdf"}')[0]
    assert e.files == ["All Papers/B/Smith 2020 - BERT: x.pdf", "other.pdf"]


def test_unterminated_entry_does_not_raise():
    assert [e.key for e in parse_bibtex("@article{a, title={ok}}\n@article{b, title={x")] == ["a"]


def lib() -> PaperLibrary:
    return PaperLibrary(list(entries().values()))


def test_match_by_file_field():
    assert lib().match(Path("/drive/tanaka.pdf")).key == "Tanaka2021-jp"


def test_match_by_title_and_truncated_title():
    # Paperpile truncates long titles and replaces ':' in file names
    pdf = Path("Devlin et al. 2019 - BERT- Pre-training of Deep Bidirectional Transformers.pdf")
    assert lib().match(pdf).key == "Devlin2019-xy"
    assert lib().match(Path("深層学習による日本語文書分類.pdf")).key == "Tanaka2021-jp"


def test_short_prefix_and_ambiguous_titles_do_not_match():
    assert lib().match(Path("Devlin 2019 - BERT.pdf")) is None
    twins = parse_bibtex(
        '@article{a2020, title="Same title here", year=2020}'
        '@article{b2021, title="Same title here", year=2021}'
    )
    library = PaperLibrary(twins)
    assert library.match(Path("X 2021 - Same title here.pdf")).key == "b2021"
    assert library.match(Path("X - Same title here.pdf")) is None


def test_normalize():
    assert normalize("BERT: Pre-training") == normalize("bert- pre training") == "bertpretraining"


def test_real_paperpile_file_name_variants():
    library = PaperLibrary(
        parse_bibtex(
            '@article{Bauer2009, title="Psychometric approaches for X: traditional and new '
            'models", year=2009}'
            '@article{NoAuthor2024, title="Boosting stochastic optimisation for '
            'high-dimensional models", year=2024}'
        )
    )
    # ':' in the title becomes ' - ' in the file name
    pdf = Path(
        "Bauer and Hussong 2009 - Psychometric approaches for X - traditional and new models.pdf"
    )
    assert library.match(pdf).key == "Bauer2009"
    # No author: a truncated title with '...' stands in for the author part
    pdf = Path(
        "Boosting stochastic optimisation for ... - "
        "Boosting stochastic optimisation for high-dimensional models.pdf"
    )
    assert library.match(pdf).key == "NoAuthor2024"


def test_latex_accents_doi_url_and_abstract():
    bib_text = r"""
    @article{Muller2022-de,
      title    = {Schr{\"o}dinger bridges \& {M}{\"u}ller--{B}rown potentials},
      author   = {M{\"u}ller, J{\"u}rgen and {\'E}mile Zola and Novak, {\v{S}}tefan},
      year     = 2022,
      doi      = {https://doi.org/10.1000/xyz123},
      abstract = {We study Schr{\"o}dinger's equation with 50\% less compute.}
    }
    @article{WithExplicitUrl,
      title = {Custom link},
      doi   = {doi:10.1000/other},
      url   = {https://arxiv.org/abs/2401.00001}
    }
    """
    m, u = parse_bibtex(bib_text)
    assert m.title == "Schrödinger bridges & Müller–Brown potentials"
    assert m.authors == "Müller, Jürgen and Émile Zola and Novak, Štefan"
    assert m.doi == "10.1000/xyz123"
    assert m.url == "https://doi.org/10.1000/xyz123"
    assert m.abstract == "We study Schrödinger's equation with 50% less compute."
    assert u.doi == "10.1000/other" and u.url == "https://arxiv.org/abs/2401.00001"
    assert clean_latex(r"{\aa}ngstr{\"o}m {\c{c}}a") == "ångström ça"

    # Accented BibTeX title matches Unicode PDF file name on disk
    library = PaperLibrary([m])
    pdf = Path("Müller et al. 2022 - Schrödinger bridges & Müller-Brown potentials.pdf")
    assert library.match(pdf).key == "Muller2022-de"


def test_authorless_colon_title_latex_macros_and_doi_matching():
    bib_text = r"""
    @article{Bert2019,
      title = {BERT: Pre-training of \emph{Deep} \textit{Bidirectional} Transformers},
      year  = 2019,
      doi   = {10.18653/v1/N19-1423}
    }
    """
    [entry] = parse_bibtex(bib_text)
    assert entry.title == "BERT: Pre-training of Deep Bidirectional Transformers"
    library = PaperLibrary([entry])
    # Authorless file name where ':' became ' - '
    assert (
        library.match(Path("BERT - Pre-training of Deep Bidirectional Transformers.pdf")).key
        == "Bert2019"
    )
    # DOI fallback from PDF opening text
    assert library.match_doi("Published at NAACL. DOI: 10.18653/v1/N19-1423.").key == "Bert2019"
    assert library.match_doi("No DOI here.") is None

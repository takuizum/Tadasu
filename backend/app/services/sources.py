"""Turn user-added sources (web pages, PDF URLs, uploaded PDFs) into indexable chunks.

Web pages go through trafilatura, which keeps the main text and drops navigation/ads.
Pages are chunked like PDFs; web chunks use page 0 ("no page").
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import httpx
import pymupdf
import trafilatura

from app.services.indexer import chunk_text

MAX_BYTES = 30 * 1024 * 1024
# Wikimedia and academic sites require a truthful client identifier with a project/contact URL
# (Wikimedia returns HTTP 403 for `Mozilla/5.0 (compatible; ...)` strings lacking a URL).
USER_AGENT = "Tadasu/0.1 (+https://github.com/takuizum/Tadasu)"


class SourceError(Exception):
    """Problem with the source itself (bad URL, no extractable text). Message is user-facing."""


@dataclass
class ExtractedSource:
    title: str
    pages: list[tuple[int, str]]
    url: str | None = None


def _usable_pdf_title(title: str | None) -> bool:
    # PDF metadata titles are often junk like "Microsoft Word - draft3.docx" or "untitled"
    if not title or len(title.strip()) < 6:
        return False
    return not re.match(
        r"(microsoft (word|powerpoint)|untitled|\S+\.(docx?|tex|dvi)$)", title, re.I
    )


def pdf_to_source(data: bytes, fallback_title: str) -> ExtractedSource:
    if not data.startswith(b"%PDF"):
        raise SourceError("PDFファイルではありません。")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            meta_title = (doc.metadata or {}).get("title")
            pages = [
                (n, chunk)
                for n, page in enumerate(doc, start=1)
                for chunk in chunk_text(page.get_text())
            ]
    except Exception as e:
        raise SourceError(f"PDFを読み込めませんでした: {e}") from e
    if not pages:
        raise SourceError(
            "PDFから文字を取り出せませんでした（スキャン画像だけのPDFの可能性があります）。"
        )
    title = meta_title.strip() if _usable_pdf_title(meta_title) else fallback_title
    return ExtractedSource(title=title, pages=pages)


def html_to_source(html: bytes | str, url: str) -> ExtractedSource:
    try:
        text = trafilatura.extract(
            html, url=url, include_comments=False, include_tables=True, favor_recall=True
        )
        meta = trafilatura.extract_metadata(html, default_url=url)
    except Exception as e:
        raise SourceError(f"ページの解析に失敗しました: {e}") from e
    pages = [(0, chunk) for chunk in chunk_text(text or "")]
    if not pages:
        raise SourceError(
            "ページから本文を取り出せませんでした（JavaScript描画専用ページの可能性があります）。"
        )
    title = meta.title.strip() if meta and meta.title else url
    return ExtractedSource(title=title, pages=pages, url=url)


def _name_from_url(url: str) -> str:
    name = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])
    return re.sub(r"\.pdf$", "", name, flags=re.I) or url


async def fetch_url(url: str, client: httpx.AsyncClient) -> ExtractedSource:
    url = url.strip()
    if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
        raise SourceError("http:// または https:// で始まるURLを指定してください。")
    async with client.stream(
        "GET", url, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    ) as r:
        r.raise_for_status()
        buf = bytearray()
        async for part in r.aiter_bytes():
            buf.extend(part)
            if len(buf) > MAX_BYTES:
                raise SourceError(
                    f"ファイルが大きすぎます（上限 {MAX_BYTES // 1024 // 1024} MB）。"
                )
        final_url = str(r.url)
        ctype = r.headers.get("content-type", "").lower()
    data = bytes(buf)
    if "pdf" in ctype or data.startswith(b"%PDF"):
        src = await asyncio.to_thread(pdf_to_source, data, _name_from_url(final_url))
        src.url = final_url
        return src
    # bytes, not str: lets trafilatura detect the charset (e.g. Shift_JIS pages)
    return await asyncio.to_thread(html_to_source, data, final_url)

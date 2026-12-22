"""API behind the settings tab: edits the .env file and applies it without a restart.

    GET /api/settings                → SettingsInfo (never contains API keys, only whether set)
    PUT /api/settings  (SettingsUpdate: only the changed fields) → SettingsInfo
    POST /api/settings/models (ModelListRequest)    → ModelList
    POST /api/settings/test (ConnectionTestRequest) → ConnectionTestResult; saves nothing

Only the fields of `SettingsUpdate` can be changed here. Access control settings
(ALLOWED_HOSTS, CORS_ORIGINS) and storage paths are left out on purpose.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.runtime import start_services, stop_background
from app.schemas import (
    ConnectionTestRequest,
    ConnectionTestResult,
    EditableSettings,
    ModelList,
    ModelListRequest,
    SecretsSet,
    SettingsInfo,
    SettingsUpdate,
)
from app.services.connection_test import check_llm, check_paperpile, check_search
from app.services.embeddings import QWEN3_QUERY_PREFIX
from app.services.env_file import update_env_file
from app.services.model_list import list_models
from app.services.retriever import Retriever

router = APIRouter(prefix="/api/settings")

_PATHS = {"paperpile_dir": "PDF フォルダ", "paperpile_bib": "BibTeX ファイル"}
_URLS = {
    "paperpile_bib_url": "BibTeX の URL",
    "ollama_base_url": "Ollama の URL",
    "openai_base_url": "OpenAI 互換 API の URL",
}


def env_path() -> Path:
    """The file to edit: the one that wins when both exist (later entries override)."""
    files = [Path(p) for p in Settings.model_config["env_file"]]  # type: ignore[union-attr]
    return next((p for p in reversed(files) if p.is_file()), files[-1])


def _overridden() -> list[str]:
    """Fields set as real environment variables, which beat anything written to .env."""
    env = {k.lower() for k in os.environ}
    return [f for f in SettingsUpdate.model_fields if f in env]


def _editable(settings: Settings) -> EditableSettings:
    values = {f: getattr(settings, f) for f in EditableSettings.model_fields}
    return EditableSettings(**{f: str(v) if isinstance(v, Path) else v for f, v in values.items()})


def _info(settings: Settings) -> SettingsInfo:
    return SettingsInfo(
        values=_editable(settings),
        defaults=_editable(Settings.model_construct()),
        secrets_set=SecretsSet(**{f: bool(getattr(settings, f)) for f in SecretsSet.model_fields}),
        overridden=_overridden(),
        env_path=str(env_path().resolve()),
    )


def _bad(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _clean(update: SettingsUpdate) -> dict[str, str]:
    """Changed fields as .env text. Raises 422 with a message for the user."""
    values: dict[str, str] = {}
    for field in (f for f in SettingsUpdate.model_fields if f in update.model_fields_set):
        v = getattr(update, field)
        if isinstance(v, bool):
            values[field] = str(v).lower()
            continue
        text = "" if v is None else str(v).strip()
        if any(ord(c) < 32 or ord(c) == 127 for c in text):
            raise _bad("改行などの制御文字は入力できません。")
        if field.endswith("_api_key") and not text.isascii():  # cannot be sent as a header
            raise _bad("APIキーに全角文字が含まれています。コピーし直してください。")
        if text and field in _PATHS:
            path = Path(text).expanduser()
            found = path.is_dir() if field == "paperpile_dir" else path.is_file()
            if not found:
                raise _bad(f"{_PATHS[field]}が見つかりません: {text}")
            text = str(path.absolute())
        if text and field in _URLS:
            try:
                url = urlparse(text)
                ok = url.scheme in ("http", "https") and bool(url.hostname)
            except ValueError:
                ok = False
            if not ok:  # the URL itself may be a secret: do not repeat it
                raise _bad(f"{_URLS[field]}は http:// か https:// で始まる形で入力してください。")
        values[field] = text
    for field in ("ollama_base_url", "openai_base_url"):  # cleared: back to the default
        if not values.get(field, "x"):
            values[field] = Settings.model_fields[field].default
    return values


def _with_embedding_defaults(values: dict[str, str], current: Settings) -> dict[str, str]:
    """Settings the page does not show but that must fit the chosen embedding model."""
    if "embedding_model" not in values:
        return values
    if values["embedding_model"] and current.embedding_provider == "none":
        values = {**values, "embedding_provider": "ollama"}
    if "EMBEDDING_QUERY_PREFIX" in os.environ:
        return values
    wants = values["embedding_model"].startswith("qwen3-embedding")
    if wants and current.embedding_query_prefix == "":
        return {**values, "embedding_query_prefix": QWEN3_QUERY_PREFIX}
    if not wants and current.embedding_query_prefix == QWEN3_QUERY_PREFIX:
        return {**values, "embedding_query_prefix": ""}
    return values


async def _checked(update: SettingsUpdate) -> dict[str, str]:
    values = await asyncio.to_thread(_clean, update)
    if locked := sorted(set(values) & set(_overridden())):
        names = "、".join(f.upper() for f in locked)
        raise _bad(f"環境変数で指定されているため、画面からは変更できません: {names}")
    return values


def _build(values: dict[str, str]) -> Settings:
    """The current settings with `values` on top. Nothing is saved."""
    try:
        return Settings(**values)
    except ValidationError as e:
        names = "、".join(str(err["loc"][0]).upper() for err in e.errors())
        raise _bad(f"値が正しくありません: {names}") from None


@router.get("", response_model=SettingsInfo)
async def read_settings(request: Request) -> SettingsInfo:
    return _info(request.app.state.settings)


@router.put("", response_model=SettingsInfo)
async def update_settings(body: SettingsUpdate, request: Request) -> SettingsInfo:
    state = request.app.state
    values = await _checked(body)
    async with state.settings_lock:
        if not values:
            return _info(state.settings)
        # A sync from the API can be stopped and continued; one from the folder cannot
        api_sync = state.paperpile_progress is not None
        if state.paperpile_sync_lock.locked() and not api_sync:
            raise HTTPException(
                status_code=409,
                detail="Paperpile の同期中です。終わってからもう一度保存してください。",
            )
        values = _with_embedding_defaults(values, state.settings)
        _build(values)
        try:
            await asyncio.to_thread(
                update_env_file, env_path(), {k.upper(): v for k, v in values.items()}
            )
        except ValueError as e:
            raise _bad(str(e)) from None
        except OSError as e:
            raise HTTPException(
                status_code=500, detail=f".env に書き込めませんでした（{e.strerror}）。"
            ) from e
        get_settings.cache_clear()
        await stop_background(state)
        start_services(state, get_settings())
        return _info(state.settings)


@router.post("/test", response_model=ConnectionTestResult)
async def test_connection(body: ConnectionTestRequest, request: Request) -> ConnectionTestResult:
    """Sends a fixed sample, never the manuscript. Keys left out are the saved ones."""
    settings = _build(await _checked(body.changes))
    if body.target == "paperpile":
        return await check_paperpile(settings, request.app.state.http)
    if body.target == "search":
        state = request.app.state
        return await check_search(settings, Retriever(state.store, settings, http=state.http))
    return await check_llm("strict" if body.target == "strict_llm" else "light", settings)


@router.post("/models", response_model=ModelList)
async def available_models(body: ModelListRequest, request: Request) -> ModelList:
    settings = _build(await _checked(body.changes))
    return await list_models(body.provider, settings, request.app.state.http)

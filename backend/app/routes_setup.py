"""API behind the first-run guide (the rest of the guide uses the settings and sources APIs).

POST /api/setup/ollama/pull   {"model": ...} → PullStatus; downloads in the background
GET  /api/setup/ollama/pull?model=...        → PullStatus
GET  /api/setup/paperpile-folders            → list[str]
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request

from app.config import Settings
from app.schemas import PullRequest, PullStatus
from app.services.embeddings import backfill_in_background

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/setup")

# The verdict model measured in eval/README.md
RECOMMENDED_LLM = "qwen3:4b-instruct"


def _allowed(settings: Settings) -> set[str]:
    """Models are gigabytes: only those Tadasu itself asks for, not any name."""
    names = {RECOMMENDED_LLM, Settings.model_fields["embedding_model"].default}
    return names | ({settings.embedding_model} if settings.embedding_model else set())


@router.post("/ollama/pull", response_model=PullStatus)
async def start_pull(body: PullRequest, request: Request) -> PullStatus:
    state = request.app.state
    if body.model not in _allowed(state.settings):
        raise HTTPException(status_code=422, detail="このモデルは画面から取得できません。")
    current = state.pulls.get(body.model)
    if current and current.state == "running":
        return current
    status = state.pulls[body.model] = PullStatus(model=body.model, state="running")
    # Not in state.background: saving the settings cancels those, and must not stop a download
    task = asyncio.create_task(_pull(state, status, state.settings.ollama_base_url))
    state.pull_tasks.add(task)
    task.add_done_callback(state.pull_tasks.discard)
    return status


@router.get("/ollama/pull", response_model=PullStatus)
async def pull_status(model: str, request: Request) -> PullStatus:
    return request.app.state.pulls.get(model) or PullStatus(model=model, state="none")


async def _pull(state, status: PullStatus, base_url: str) -> None:
    layers: dict[str, tuple[int, int]] = {}  # digest → (completed, total)
    try:
        # No read limit: Ollama is silent while it verifies a large file
        async with state.http.stream(
            "POST",
            f"{base_url.rstrip('/')}/api/pull",
            json={"model": status.model},
            timeout=httpx.Timeout(10, read=None),
        ) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("error"):
                    raise RuntimeError(event["error"])
                if event.get("total"):
                    layers[event["digest"]] = (event.get("completed", 0), event["total"])
                    status.completed = sum(done for done, _ in layers.values())
                    status.total = sum(total for _, total in layers.values())
                if event.get("status") == "success":
                    status.state = "done"
        if status.state != "done":  # connection closed early, e.g. Ollama was quit
            raise RuntimeError("the download ended early")
    except httpx.ConnectError:
        status.state = "failed"
        status.message = "Ollama に接続できません。起動しているか確認してください。"
        return
    except Exception as e:
        log.warning("pulling %s failed: %s", status.model, e)
        status.state = "failed"
        status.message = (
            "取得できませんでした。ネットワークとディスクの空きを確認し、もう一度試してください"
            "（続きから再開します）。"
        )
        return
    # Otherwise the waiting backfill notices only at its next retry
    if state.vectors and status.model == state.settings.embedding_model:
        state.background.add(asyncio.create_task(backfill_in_background(state.vectors)))


def find_paperpile_folders(home: Path) -> list[Path]:
    """Paperpile folders of Google Drive for desktop, in its usual places on a Mac."""
    roots = [*home.glob("Library/CloudStorage/GoogleDrive-*/*"), home / "Google Drive", home]
    roots += (home / "Google Drive").glob("*")
    found = []
    for root in roots:
        try:
            if (folder := root / "Paperpile").is_dir() and folder not in found:
                found.append(folder)
        except OSError:  # no permission, or Drive is not answering
            continue
    return found


@router.get("/paperpile-folders", response_model=list[str])
async def paperpile_folders() -> list[str]:
    if sys.platform != "darwin":
        return []
    return [str(p) for p in await asyncio.to_thread(find_paperpile_folders, Path.home())]

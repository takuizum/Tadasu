import asyncio

import httpx

from app.config import Settings
from app.services.model_list import list_models


def test_openai_compatible_list_leaves_out_models_that_cannot_answer_in_text():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        ids = ["gpt-x", "text-embedding-3-small", "whisper-1", "gpt-x-mini", "gpt-x"]
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    settings = Settings(_env_file=None, openai_base_url="https://h/v1/", openai_api_key="k")
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = asyncio.run(list_models("openai", settings, http))
    assert [m.id for m in result.models] == ["gpt-x", "gpt-x-mini"]
    assert str(seen[0].url) == "https://h/v1/models"
    assert seen[0].headers["authorization"] == "Bearer k"


def test_openai_compatible_list_failure_is_explained():
    settings = Settings(_env_file=None, openai_base_url="https://h/v1")
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(401)))
    result = asyncio.run(list_models("openai", settings, http))
    assert not result.ok and "APIキーが無効" in (result.message or "")

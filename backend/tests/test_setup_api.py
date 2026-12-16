"""First-run guide: downloading Ollama models and finding the Paperpile folder."""

import json
import time

import httpx
import pytest

from app.routes_setup import RECOMMENDED_LLM, find_paperpile_folders

PULL = "/api/setup/ollama/pull"


def use_ollama(client, handler):
    client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))


def lines(*events):
    return httpx.Response(200, text="\n".join(json.dumps(e) for e in events))


def finished(client, model=RECOMMENDED_LLM):
    for _ in range(100):
        s = client.get(PULL, params={"model": model}).json()
        if s["state"] != "running":
            return s
        time.sleep(0.01)
    raise AssertionError("still running")


def test_pull_adds_up_the_layers(client):
    seen = []

    def ollama(request):
        seen.append((request.url.path, json.loads(request.content)))
        return lines(
            {"status": "pulling manifest"},
            {"status": "pulling a", "digest": "a", "total": 100},
            {"status": "pulling a", "digest": "a", "total": 100, "completed": 100},
            {"status": "pulling b", "digest": "b", "total": 20, "completed": 20},
            {"status": "success"},
        )

    use_ollama(client, ollama)
    assert client.get(PULL, params={"model": RECOMMENDED_LLM}).json()["state"] == "none"
    assert client.post(PULL, json={"model": RECOMMENDED_LLM}).status_code == 200
    s = finished(client)
    assert (s["state"], s["completed"], s["total"]) == ("done", 120, 120)
    assert seen == [("/api/pull", {"model": RECOMMENDED_LLM})]


@pytest.mark.parametrize(
    "events", [[{"error": "no space left"}], [{"status": "pulling manifest"}], ["not an object"]]
)
def test_pull_failure_is_reported_and_can_be_repeated(client, events):
    use_ollama(client, lambda _: lines(*events))
    client.post(PULL, json={"model": RECOMMENDED_LLM})
    s = finished(client)
    assert s["state"] == "failed" and "もう一度" in s["message"]
    use_ollama(client, lambda _: lines({"status": "success"}))
    client.post(PULL, json={"model": RECOMMENDED_LLM})
    assert finished(client)["state"] == "done"


def test_pull_without_ollama(client):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    use_ollama(client, refuse)
    client.post(PULL, json={"model": RECOMMENDED_LLM})
    assert "Ollama に接続できません" in finished(client)["message"]


def test_only_models_tadasu_needs_are_downloaded(client):
    use_ollama(client, lambda _: pytest.fail("must not be called"))
    assert client.post(PULL, json={"model": "huge:700b"}).status_code == 422


def test_paperpile_folder_is_found(tmp_path):
    assert find_paperpile_folders(tmp_path) == []
    drive = tmp_path / "Library/CloudStorage/GoogleDrive-me@example.com/マイドライブ/Paperpile"
    drive.mkdir(parents=True)
    (tmp_path / "Google Drive/My Drive/Paperpile").mkdir(parents=True)
    assert find_paperpile_folders(tmp_path) == [
        drive,
        tmp_path / "Google Drive/My Drive/Paperpile",
    ]

import json


def read_events(client, job_id):
    events = []
    with client.stream("GET", f"/api/check/{job_id}/stream") as r:
        assert r.status_code == 200
        event = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                events.append((event, json.loads(line[6:])))
    return events


def test_check_streams_results_then_done(client):
    text = "水は100度で沸騰する。氷は摂氏0度で融けて水になる。"
    body = {"segments": [{"hash": "s1", "text": text}]}
    job_id = client.post("/api/check", json=body).json()["job_id"]
    events = read_events(client, job_id)
    assert [e for e, _ in events] == ["result", "result", "done"]
    starts = sorted(d["claim"]["start"] for e, d in events if e == "result")
    assert starts == [0, 12]
    assert all(d["status"] == "unverified" for e, d in events if e == "result")


def test_job_is_consumed_once(client):
    job_id = client.post("/api/check", json={"segments": []}).json()["job_id"]
    assert [e for e, _ in read_events(client, job_id)] == ["done"]
    assert client.get(f"/api/check/{job_id}/stream").status_code == 404

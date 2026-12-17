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
    # How many claims are finished: 0 first, then after each result
    assert [e for e, _ in events] == [
        "progress",
        "result",
        "progress",
        "result",
        "progress",
        "done",
    ]
    assert [d for e, d in events if e == "progress"] == [
        {"done": 0, "total": 2},
        {"done": 1, "total": 2},
        {"done": 2, "total": 2},
    ]
    starts = sorted(d["claim"]["start"] for e, d in events if e == "result")
    assert starts == [0, 12]
    assert all(d["status"] == "unverified" for e, d in events if e == "result")


def test_job_is_consumed_once(client):
    job_id = client.post("/api/check", json={"segments": []}).json()["job_id"]
    assert [e for e, _ in read_events(client, job_id)] == ["done"]
    assert client.get(f"/api/check/{job_id}/stream").status_code == 404


def test_skip_excludes_approved_claims_and_forced_span_is_one_claim(client):
    para = "水は100度で沸騰する。氷は摂氏0度で融けて水になる。"
    body = {
        "segments": [
            {"hash": "p", "text": para},
            # Too short for the automatic filter, but the user selected it
            {"hash": "f", "text": "  沸点は高い。 ", "forced": True, "context": para},
        ],
        "skip": ["水は100度で沸騰する。"],
    }
    job_id = client.post("/api/check", json=body).json()["job_id"]
    results = [d for e, d in read_events(client, job_id) if e == "result"]
    claims = sorted((d["claim"]["segment_hash"], d["claim"]["text"]) for d in results)
    assert claims == [("f", "沸点は高い。"), ("p", "氷は摂氏0度で融けて水になる。")]
    forced = next(d for d in results if d["claim"]["segment_hash"] == "f")
    assert (forced["claim"]["start"], forced["claim"]["end"]) == (2, 8)

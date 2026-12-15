"""The API has no login, so it must only answer the user's own browser on this machine."""

PDF = {"Content-Type": "application/pdf"}


def test_foreign_host_is_refused(client):
    # DNS rebinding: an attacker's domain re-pointed at 127.0.0.1 reaches the server
    # with its own name in the Host header
    assert client.get("/api/sources", headers={"Host": "attacker.example:8000"}).status_code == 403
    for host in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_cross_site_writes_are_refused(client):
    evil = {"Origin": "https://evil.example"}
    r = client.post("/api/sources/pdf?filename=x.pdf", content=b"%PDF-1.4", headers=PDF | evil)
    assert r.status_code == 403
    r = client.post("/api/check", json={"segments": []}, headers=evil)
    assert r.status_code == 403
    assert client.delete("/api/sources/1", headers=evil).status_code == 403


def test_own_page_and_dev_server_may_write(client):
    for origin in ("http://localhost:8000", "http://localhost:5173"):
        r = client.post("/api/check", json={"segments": []}, headers={"Origin": origin})
        assert r.status_code == 200


def test_pdf_upload_needs_pdf_content_type(client):
    # text/plain is a "simple" request a cross-site form could send without a preflight
    r = client.post("/api/sources/pdf?filename=x.pdf", content=b"%PDF-1.4")
    assert r.status_code == 415

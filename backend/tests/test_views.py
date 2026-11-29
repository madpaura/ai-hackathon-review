"""Saved grid views: per-user, shared, update/rename, permissions, page scoping."""


def _login(client, H, name):
    client.post("/api/users", json={"username": name, "password": "secret123", "role": "reviewer"}, headers=H)
    tok = client.post("/api/auth/login", data={"username": name, "password": "secret123"}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def test_saved_views(client, admin_headers):
    H = admin_headers
    A, B = _login(client, H, "viewer_a"), _login(client, H, "viewer_b")
    state = {"grid": {"columnVisibility": {"hiddenColIds": ["impact"]}}, "quick": "top"}
    v = client.post("/api/views", json={"name": "Top only", "state": state}, headers=A).json()
    assert v["mine"] and v["page"] == "ideas" and not v["shared"]
    assert client.post("/api/views", json={"name": "Top only", "state": {}}, headers=A).status_code == 409
    assert [x["name"] for x in client.get("/api/views", headers=B).json() if x["name"] == "Top only"] == []

    # share -> visible to others, read-only for them
    client.patch(f"/api/views/{v['id']}", json={"shared": True}, headers=A)
    seen = next(x for x in client.get("/api/views", headers=B).json() if x["id"] == v["id"])
    assert not seen["mine"] and seen["owner"] == "viewer_a" and seen["state"]["quick"] == "top"
    assert client.patch(f"/api/views/{v['id']}", json={"name": "hijack"}, headers=B).status_code == 403
    assert client.delete(f"/api/views/{v['id']}", headers=B).status_code == 403

    # owner updates the layout and renames
    r = client.patch(f"/api/views/{v['id']}", json={"name": "Top tier", "state": {"quick": "all"}}, headers=A).json()
    assert r["name"] == "Top tier" and r["state"] == {"quick": "all"}

    # page scoping
    client.post("/api/views", json={"name": "Final", "state": {}, "page": "final"}, headers=A)
    assert all(x["page"] == "ideas" for x in client.get("/api/views", headers=A).json())
    assert [x["name"] for x in client.get("/api/views?page=final", headers=A).json()] == ["Final"]

    assert client.delete(f"/api/views/{v['id']}", headers=A).status_code == 200
    assert all(x["id"] != v["id"] for x in client.get("/api/views", headers=A).json())

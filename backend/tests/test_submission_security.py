"""Submission portal protection: headers, rate limits, bad-link blocking, email codes, activity log, sign-in lockout."""
from app.services import guard

from .test_final_round import _ensure_ideas


def _open_link(client, H):
    """A shortlisted idea with an active link on an open portal. Returns (idea, public API prefix)."""
    _ensure_ideas(client, H)
    idea = next(i for i in client.get("/api/ideas", headers=H).json() if i["status"] in ("AI_SCREENED", "IN_REVIEW"))
    client.post(f"/api/ideas/{idea['id']}/transition", json={"to": "SHORTLISTED", "reason": "ok"}, headers=H)
    client.put("/api/final-round/config", json={"portal_open": True, "deadline": "", "max_mb": {"source": 5, "doc": 2, "video": 1}}, headers=H)
    client.post("/api/final-round/links/activate", json={"ids": [idea["id"]], "active": True}, headers=H)
    url = client.get(f"/api/final-round/links/{idea['id']}", headers=H).json()["url"]
    return idea, "/api/public/submission/" + url.rsplit("/", 1)[1]


def _close(client, H):
    client.put("/api/final-round/config", json={"portal_open": False, "require_email_code": False}, headers=H)


def test_limiter_window_and_blocks():
    lim = guard.Limiter()
    assert all(lim.hit("k", 3, 60) == 0 for _ in range(3))
    wait = lim.hit("k", 3, 60)
    assert 1 <= wait <= 60
    assert lim.count("k", 60) == 3  # refused hits are not counted
    assert lim.hit("bytes", 100, 60, cost=80) == 0 and lim.hit("bytes", 100, 60, cost=30) > 0
    lim.block("b", 30)
    assert 0 < lim.blocked("b") <= 30 and lim.blocked("other") == 0


def test_private_headers_and_bad_link_blocking(client, admin_headers):
    H = admin_headers
    idea, P = _open_link(client, H)
    r = client.get(P)
    assert r.status_code == 200
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert "noindex" in r.headers["x-robots-tag"] and r.headers["x-frame-options"] == "DENY"
    assert "referrer-policy" not in client.get("/api/health").headers  # only the private pages

    # guessing links: after 20 unknown tokens the address is blocked, even for a real link
    for i in range(20):
        assert client.get(f"/api/public/submission/guess-{i}").status_code == 404
    r = client.get(P)
    assert r.status_code == 429 and "Retry-After" in r.headers
    guard.limiter.reset()
    assert client.get(P).status_code == 200
    _close(client, H)


def test_upload_rate_limit_is_logged_and_flagged(client, admin_headers):
    H = admin_headers
    idea, P = _open_link(client, H)
    codes = [client.post(f"{P}/upload/doc", files={"file": ("d.md", b"# deck")}).status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]
    act = client.get(f"/api/final-round/links/{idea['id']}/activity", headers=H).json()
    actions = [e["action"] for e in act["events"]]
    assert actions.count("upload") == 10 and actions.count("rate_limited") == 1  # logged once a minute, not per refusal
    assert act["addresses"][0]["ip"] == "testclient"
    row = next(x for x in client.get("/api/final-round/links", headers=H).json()["links"] if x["idea_id"] == idea["id"])
    assert any("too many requests" in a for a in row["alerts"])
    assert client.get(f"/api/final-round/links/{idea['id']}/activity").status_code == 401  # admins only
    _close(client, H)


def test_email_code_gates_changes(client, admin_headers, monkeypatch):
    H = admin_headers
    from app.services import notify
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(notify, "send_direct", lambda db, to, subject, body: sent.append((to, subject, body)))
    client.put("/api/email/config", json={"address_pattern": "{employee_id}@example.com"}, headers=H)
    idea, P = _open_link(client, H)
    cfg = client.put("/api/final-round/config", json={"require_email_code": True}, headers=H).json()
    assert cfg["require_email_code"] is True

    v = client.get(P).json()
    assert v["code_required"] and not v["verified"] and "•" in v["email_hint"] and v["email_hint"].endswith("@example.com")
    r = client.post(f"{P}/upload/doc", files={"file": ("d.md", b"# deck")})
    assert r.status_code == 401 and "code" in r.json()["detail"]
    assert client.post(f"{P}/details", json={"notes": "x"}).status_code == 401
    assert client.post(f"{P}/submit").status_code == 401

    # ask for a code: emailed (never stored in the Outbox), one request a minute
    r = client.post(f"{P}/code").json()
    assert r["minutes"] == 10 and "•" in r["sent_to"]
    to, subject, body = sent[-1]
    code = subject.split(" ")[0]
    assert len(code) == 6 and code.isdigit() and f"## {code}" in body and to.endswith("@example.com")
    assert not any(code in n["body"] for n in client.get(f"/api/notifications?idea_id={idea['id']}", headers=H).json())
    assert client.post(f"{P}/code").status_code == 429

    wrong = "000000" if code != "000000" else "111111"
    r = client.post(f"{P}/code/verify", json={"code": wrong})
    assert r.status_code == 400 and "4 tries left" in r.json()["detail"]
    s = client.post(f"{P}/code/verify", json={"code": code}).json()["session"]
    assert client.post(f"{P}/code/verify", json={"code": code}).status_code == 400  # one use only
    S = {"X-Submit-Session": s}
    assert client.get(P, headers=S).json()["verified"] is True
    assert client.post(f"{P}/upload/doc", files={"file": ("d.md", b"# deck")}, headers=S).status_code == 200
    assert client.post(f"{P}/upload/doc", files={"file": ("d.md", b"# deck")}, headers={"X-Submit-Session": s[:-2] + "00"}).status_code == 401

    # five wrong guesses spend a code
    guard.limiter.reset()
    client.post(f"{P}/code")
    code2 = sent[-1][1].split(" ")[0]
    bad = "123456" if code2 != "123456" else "654321"
    for _ in range(4):
        client.post(f"{P}/code/verify", json={"code": bad})
    assert "Too many wrong codes" in client.post(f"{P}/code/verify", json={"code": bad}).json()["detail"]
    assert "expired" in client.post(f"{P}/code/verify", json={"code": code2}).json()["detail"]
    act = client.get(f"/api/final-round/links/{idea['id']}/activity", headers=H).json()
    assert [e["action"] for e in act["events"]].count("code_wrong") == 6 and "code_ok" in [e["action"] for e in act["events"]]

    # a new link ends verified sessions
    new = client.post(f"/api/final-round/links/{idea['id']}/regenerate", headers=H).json()["url"]
    P2 = "/api/public/submission/" + new.rsplit("/", 1)[1]
    assert client.get(P2, headers=S).json()["verified"] is False
    assert client.post(f"{P2}/upload/doc", files={"file": ("d.md", b"# deck")}, headers=S).status_code == 401

    # a broken mail server is reported, not swallowed
    def boom(*a, **k):
        raise notify.SMTPConfigError("no host")
    monkeypatch.setattr(notify, "send_direct", boom)
    guard.limiter.reset()
    assert client.post(f"{P2}/code").status_code == 503
    _close(client, H)


def test_sign_in_lockout(client, admin_headers):
    for _ in range(5):
        assert client.post("/api/auth/login", data={"username": "admin", "password": "wrong"}).status_code == 401
    r = client.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
    assert r.status_code == 429 and "sign-in" in r.json()["detail"]
    # other accounts from the same address are not locked by this
    assert client.post("/api/auth/login", data={"username": "someone", "password": "x"}).status_code == 401
    guard.limiter.reset()
    assert client.post("/api/auth/login", data={"username": "admin", "password": "admin123"}).status_code == 200

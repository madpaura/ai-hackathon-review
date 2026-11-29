"""LLM connections against a fake LiteLLM-style gateway (OpenAI-compatible + /model/info)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

KEY = "sk-litellm-test-123"
CALLS: list[dict] = []


class Gateway(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self._send(401, {"error": {"message": "invalid key"}})
            return False
        return True

    def do_GET(self):
        if not self._authed():
            return
        if self.path == "/v1/models":
            self._send(200, {"data": [{"id": m, "object": "model"} for m in ("team-gpt", "team-vision", "team-embed")]})
        elif self.path == "/model/info":
            self._send(200, {"data": [
                {"model_name": "team-gpt", "model_info": {"supports_vision": False, "mode": "chat", "max_input_tokens": 128000}},
                {"model_name": "team-vision", "model_info": {"supports_vision": True, "mode": "chat"}},
                {"model_name": "team-embed", "model_info": {"mode": "embedding"}}]})
        else:
            self._send(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self._authed():
            return
        CALLS.append({"path": self.path, "body": body})
        if self.path == "/v1/embeddings":
            self._send(200, {"data": [{"embedding": [0.1] * 16, "index": i} for i, _ in enumerate(body["input"])],
                             "model": body["model"], "usage": {"prompt_tokens": 1, "total_tokens": 1}})
            return
        rf = (body.get("response_format") or {}).get("type")
        if rf == "json_schema":  # like many proxied/local models
            self._send(400, {"error": {"message": "response_format json_schema is not supported for this model"}})
            return
        self._send(200, {"id": "x", "object": "chat.completion", "model": body["model"], "created": 0,
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": json.dumps({"ok": True, "note": "ready"})}}],
                         "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}})

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def gateway():
    srv = HTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_connections_roles_and_fallback(client, admin_headers, gateway):
    H = admin_headers
    before = client.get("/api/llm/roles", headers=H).json()
    conns = client.get("/api/llm/connections", headers=H).json()
    assert any(c["kind"] == "mock" for c in conns)  # seeded

    # probe an unsaved form: wrong key, then right key (URL without /v1 gets it appended)
    bad = client.post("/api/llm/probe", json={"kind": "openai_compatible", "base_url": gateway, "api_key": "nope"}, headers=H).json()
    assert not bad["ok"] and "Authentication" in bad["error"]
    good = client.post("/api/llm/probe", json={"kind": "openai_compatible", "base_url": gateway, "api_key": KEY}, headers=H).json()
    assert good == {**good, "ok": True, "models": 3, "vision_models": 1, "embedding_models": 1}

    c = client.post("/api/llm/connections", json={"name": "LiteLLM", "kind": "openai_compatible", "base_url": gateway,
                                                  "api_key": KEY}, headers=H).json()
    assert c["base_url"] == gateway + "/v1" and c["key_set"] and "api_key" not in c and KEY not in json.dumps(c)
    assert client.post("/api/llm/connections", json={"name": "x", "kind": "openai_compatible", "base_url": ""},
                       headers=H).status_code == 400
    models = {m["id"]: m for m in client.get(f"/api/llm/connections/{c['id']}/models", headers=H).json()["models"]}
    assert models["team-vision"]["vision"] is True and models["team-gpt"]["vision"] is False
    assert models["team-embed"]["embedding"] and models["team-gpt"]["context"] == 128000

    # roles: validation
    mock = next(x for x in conns if x["kind"] == "mock")
    r = client.put("/api/llm/roles", json={"text": {"connection_id": c["id"], "model": ""}, "vision": {}, "embedding": {}}, headers=H)
    assert r.status_code == 400 and "choose a model" in r.json()["detail"]
    r = client.put("/api/llm/roles", json={"text": {"connection_id": mock["id"]}, "vision": {},
                                           "embedding": {"connection_id": mock["id"], "model": "x"}}, headers=H)
    assert r.status_code == 400 and "no embeddings API" in r.json()["detail"]

    # roles: text + vision + embeddings on the gateway
    r = client.put("/api/llm/roles", json={"text": {"connection_id": c["id"], "model": "team-gpt"},
                                           "vision": {"connection_id": c["id"], "model": "team-vision"},
                                           "embedding": {"connection_id": c["id"], "model": "team-embed"}, "effort": "medium"}, headers=H)
    assert r.status_code == 200, r.text
    CALLS.clear()
    t = client.post("/api/llm/roles/text/test", headers=H).json()
    assert t["ok"] and t["response"] == {"ok": True, "note": "ready"} and t["label"] == "LiteLLM:team-gpt"
    kinds = [(x["body"].get("response_format") or {}).get("type") for x in CALLS if x["path"] == "/v1/chat/completions"]
    assert kinds == ["json_schema", "json_object"]  # strict schema rejected -> automatic JSON-mode fallback
    e = client.post("/api/llm/roles/embedding/test", headers=H).json()
    assert e["ok"] and e["response"]["dimensions"] == 16

    # cannot delete or disable a connection a role depends on
    assert client.delete(f"/api/llm/connections/{c['id']}", headers=H).status_code == 409

    # stored key is encrypted at rest
    from app.db import SessionLocal
    from app.models import LLMConnection
    with SessionLocal() as db:
        assert KEY not in db.get(LLMConnection, c["id"]).api_key_enc

    # restore so other tests keep using the offline mock
    client.put("/api/llm/roles", json={"text": {"connection_id": mock["id"]}, "vision": {"connection_id": None},
                                       "embedding": {"connection_id": None}, "effort": before["effort"]}, headers=H)
    assert client.delete(f"/api/llm/connections/{c['id']}", headers=H).status_code == 200

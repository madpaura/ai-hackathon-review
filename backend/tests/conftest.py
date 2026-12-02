import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_tmp = tempfile.mkdtemp(prefix="hrs-test-")
os.environ["HRS_DATA_DIR"] = _tmp
os.environ["HRS_DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["HRS_ATTACHMENT_ROOTS"] = str(ROOT / "samples" / "out")
os.environ["HRS_LLM_PROVIDER"] = "mock"
os.environ["HRS_LLM_CONCURRENCY"] = "4"
os.environ["HRS_BACKUP_SCHEDULER"] = "false"  # no automatic backups during tests
os.environ["HRS_ALLOW_IDEA_DELETE"] = "false"  # never inherit a developer's local .env; tests opt in explicitly
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

SAMPLES = ROOT / "samples" / "out"
if not (SAMPLES / "ideas.xlsx").exists():
    import subprocess
    subprocess.run([sys.executable, str(ROOT / "samples" / "generate_samples.py")], check=True)


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def admin_headers(client):
    r = client.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    # keep the suite fast: Docling (if installed) is covered by an opt-in test
    client.put("/api/settings", json={"extractor_chain": ["builtin"]}, headers=h)
    return h


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Rate-limit counters are in memory and shared by the whole run: start each test clean."""
    from app.services import guard
    guard.limiter.reset()
    yield

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, select, text

from .auth import hash_password
from .llm import connections
from .config import get_settings
from .db import Base, SessionLocal, engine
from .models import User
from .routers import (admin, auth, backups, external, final_round, finals, form, ideas, llm, notifications, theme,
                      reference, workflow)
from .services import fields
from .services import finals as _finals, jobs, notify, phase1, phase2, prompts  # noqa: F401 — modules register jobs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()


def auto_migrate() -> None:
    """Add columns introduced after a database was created (additive changes only)."""
    insp = inspect(engine)
    existing_tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.default is not None and getattr(col.default, "is_scalar", False):
                    v = col.default.arg
                    default = f" DEFAULT {int(v) if isinstance(v, bool) else repr(v) if isinstance(v, str) else v}"
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl_type}{default}'))
                logging.getLogger(__name__).info("auto-migrate: added %s.%s", table.name, col.name)


def init_db() -> None:
    Base.metadata.create_all(engine)
    auto_migrate()
    with SessionLocal() as db:
        prompts.seed(db)
        connections.seed(db)
        fields.seed(db)
        if not db.scalar(select(User).where(User.role == "admin")):
            db.add(User(username=settings.admin_username, full_name="Administrator", role="admin",
                        password_hash=hash_password(settings.admin_password)))
            db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    jobs.recover_on_startup()
    from .services import backup
    backup.start_scheduler()
    yield


class PrivatePageHeaders:
    """Submission links carry a secret in the URL: keep it out of Referer headers, caches and search engines,
    and don't let other sites frame the page."""
    HEADERS = [(b"referrer-policy", b"no-referrer"), (b"cache-control", b"no-store"),
               (b"x-robots-tag", b"noindex, nofollow"), (b"x-frame-options", b"DENY"),
               (b"x-content-type-options", b"nosniff")]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if "/submit/" not in path and "/api/public/" not in path:
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                drop = {k for k, _ in self.HEADERS}
                message["headers"] = [(k, v) for k, v in message.get("headers", []) if k.lower() not in drop] + self.HEADERS
            await send(message)
        await self.app(scope, receive, send_with_headers)


app = FastAPI(title="AI Hackathon Review System", version="1.0", lifespan=lifespan)
app.add_middleware(PrivatePageHeaders)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.include_router(auth.router)
app.include_router(ideas.router)
app.include_router(admin.router)
app.include_router(notifications.router)
app.include_router(llm.router)
app.include_router(workflow.router)
app.include_router(backups.router)
app.include_router(external.router)
app.include_router(finals.router)
app.include_router(reference.router)
app.include_router(form.router)
app.include_router(final_round.admin)
app.include_router(final_round.public)
app.include_router(theme.router)
app.include_router(theme.public)


@app.get("/api/health")
def health():
    return {"ok": True}


# Serve the built SPA (frontend/dist) when present: single-process deployment.
_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Not found")  # unknown API routes must not fall through to the SPA
        f = _dist / path
        if path and f.is_file() and _dist in f.resolve().parents:
            return FileResponse(f)
        return FileResponse(_dist / "index.html")

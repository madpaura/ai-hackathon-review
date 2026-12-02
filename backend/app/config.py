"""Static configuration from environment / .env (prefix HRS_).

Runtime-tunable values (LLM provider/model, blind mode, quotas) live in the
`settings` table and are read through app.settings_store, which falls back to
these defaults.
"""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), env_prefix="HRS_", extra="ignore")

    database_url: str = "sqlite:///./data/hackathon.db"
    data_dir: Path = Path("./data")
    secret_key: str = "change-me-in-production-please-use-32+chars"
    token_ttl_minutes: int = 720
    admin_username: str = "admin"
    admin_password: str = "admin123"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Attachments: local paths must be under one of these roots (os.pathsep or comma separated).
    attachment_roots: str = ""
    # JSON map of host -> header value used for Authorization when downloading URLs,
    # e.g. {"contoso.sharepoint.com": "Bearer eyJ..."}
    url_auth_headers: str = "{}"
    max_download_mb: int = 50
    max_repo_mb: int = 200

    # LLM defaults (overridable at runtime from the Admin > Settings page)
    llm_provider: str = "mock"  # anthropic | openai | azure | ollama | mock
    llm_model: str = ""  # strong model (scoring, evaluation)
    llm_model_fast: str = ""  # cheap model (wikis, cluster names)
    llm_effort: str = "medium"  # anthropic effort: low|medium|high|xhigh|max
    llm_concurrency: int = 4  # legacy: default for parallel_ideas
    # Parallelism defaults (live-tunable in Admin > AI models > Parallel processing)
    parallel_ideas: int = 0  # 0 = llm_concurrency
    parallel_docs: int = 3
    llm_max_concurrent: int = 8
    vision_max_concurrent: int = 4
    extract_max_concurrent: int = 2
    parallel_eval: int = 3
    embedding_provider: str = "local"  # local | openai | azure | ollama
    embedding_model: str = ""

    openai_base_url: str = ""
    azure_endpoint: str = ""
    azure_api_version: str = "2024-10-21"
    ollama_base_url: str = "http://localhost:11434/v1"

    use_docling: bool = True  # used only if docling is importable
    # Development aid: allow admins to permanently delete imported ideas (and everything linked to them).
    # Keep false on servers holding real submissions.
    allow_idea_delete: bool = False
    # Automatic backups (Admin > Backups sets how often); false switches the background checker off entirely
    backup_scheduler: bool = True
    worker_threads: int = 4

    # Behind a reverse proxy (nginx, a load balancer) every request seems to come from the proxy, so rate
    # limits would lump all teams together. Set to the number of proxies in front of the app (usually 1)
    # to take the client address from X-Forwarded-For instead. Leave 0 when clients connect directly.
    proxy_hops: int = 0
    # Uploads to the public submission portal that may run at the same time (all teams together)
    public_upload_slots: int = 16

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def attachment_root_list(self) -> list[Path]:
        import os
        parts = [p for chunk in self.attachment_roots.split(",") for p in chunk.split(os.pathsep)]
        return [Path(p).expanduser().resolve() for p in parts if p.strip()]


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.files_dir.mkdir(parents=True, exist_ok=True)
    return s

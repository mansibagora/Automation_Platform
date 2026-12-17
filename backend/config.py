import os
from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    portal_host: str = "0.0.0.0"
    portal_port: int = 8000
    portal_db_path: str = "portal.db"
    catalogue_path: str = "automations.json"

    github_app_id: Optional[str] = None
    github_installation_id: Optional[str] = None
    github_private_key_path: Optional[str] = None
    github_private_key: Optional[str] = None
    github_allowed_workflow: Optional[str] = "hana_start.yml"
    github_org: Optional[str] = None
    github_repo: Optional[str] = None
    github_api_base_url: str = "https://api.github.com"
    github_web_base_url: str = "https://github.com"
    github_api_version: str = "2022-11-28"
    github_default_branch: str = "main"
    github_branch_override: Optional[str] = None
    github_timeout_seconds: float = 15.0
    github_sync_timeout_seconds: float = 10.0
    force_mock_mode: bool = False
    github_run_lookup_attempts: int = 4
    github_run_lookup_delay_seconds: float = 1.5
    github_send_portal_metadata_inputs: bool = False

    portal_secret_key: str = "portal-dev-secret-key"
    session_ttl_minutes: int = 480
    designated_approver: str = "approver_user"
    default_portal_user: str = "engineer_user"
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://localhost:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_github_repo(self) -> Optional[str]:
        repo = (self.github_repo or "").strip().strip("/")
        if not repo:
            return None
        if "/" not in repo and self.github_org:
            return f"{self.github_org.strip().strip('/')}/{repo}"
        return repo

    @property
    def resolved_github_api_base(self) -> str:
        return self.github_api_base_url.rstrip("/")

    @property
    def resolved_github_web_base(self) -> str:
        return self.github_web_base_url.rstrip("/")

    @property
    def resolved_github_private_key_path(self) -> Optional[str]:
        path = (self.github_private_key_path or "").strip()
        if not path:
            return None
        if os.path.isabs(path):
            return path
        return os.path.join(os.path.dirname(__file__), path)

    @property
    def resolved_github_private_key(self) -> Optional[str]:
        inline_key = (self.github_private_key or "").strip()
        if inline_key:
            return inline_key.replace("\\n", "\n")
        key_path = self.resolved_github_private_key_path
        if key_path and os.path.isfile(key_path):
            with open(key_path, "r", encoding="utf-8") as f:
                content = f.read().strip()
            return content or None
        return None

    @property
    def github_app_configured(self) -> bool:
        return bool(
            (self.github_app_id or "").strip()
            and (self.github_installation_id or "").strip()
            and self.resolved_github_private_key
        )

    @property
    def resolved_allowed_workflow(self) -> Optional[str]:
        wf = (self.github_allowed_workflow or "").strip()
        return wf or None

    @property
    def resolved_catalogue_path(self) -> str:
        return os.path.join(os.path.dirname(__file__), self.catalogue_path)

    model_config = {
        "env_file": os.path.join(os.path.dirname(__file__), ".env"),
        "extra": "ignore"
    }


settings = Settings()

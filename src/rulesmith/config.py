"""Settings (environment) and per-app configuration files."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from rulesmith.rules.models import Action

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)
load_dotenv(override=False)

DEFAULT_PORT = 8640


@dataclass
class Settings:
    home: Path
    llm: str  # auto | claude | heuristic | replay
    model: str
    effort: str
    demo_url: str
    record_dir: Path
    record: bool

    @property
    def has_api_key(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))

    @property
    def engine(self) -> str:
        """The engine `auto` resolves to."""
        if self.llm == "auto":
            return "claude" if self.has_api_key else "heuristic"
        return self.llm


def settings() -> Settings:
    home = Path(os.environ.get("RULESMITH_HOME", PROJECT_ROOT / ".rulesmith"))
    return Settings(
        home=home,
        llm=os.environ.get("RULESMITH_LLM", "auto").lower(),
        model=os.environ.get("RULESMITH_MODEL", "claude-opus-5-5"),
        effort=os.environ.get("RULESMITH_EFFORT", "high"),
        demo_url=os.environ.get("RULESMITH_DEMO_URL", f"http://127.0.0.1:{DEFAULT_PORT}/demo").rstrip("/"),
        record_dir=Path(os.environ.get("RULESMITH_RECORDINGS", PROJECT_ROOT / "recordings")),
        record=os.environ.get("RULESMITH_RECORD") == "1",
    )


class ExploreOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    discover_tabs: bool = True
    max_pages: int = 10
    follow_detail: bool = True


class PageTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    url: str
    schema_path: str = Field(alias="schema")
    ground_truth: str | None = None
    steps: list[Action] = Field(default_factory=list, description="Login/setup steps run before exploring")
    explore: ExploreOptions = Field(default_factory=ExploreOptions)
    description: str | None = None


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str | None = None
    base_url: str
    pages: list[PageTarget]
    listed: bool = Field(True, description="false hides test releases of another app from the UI")
    path: str | None = None

    def page(self, page_id: str) -> PageTarget:
        for p in self.pages:
            if p.id == page_id:
                return p
        raise KeyError(f"app {self.name} has no page '{page_id}' (have: {[p.id for p in self.pages]})")

    def resolve(self, rel: str) -> Path:
        base = Path(self.path).parent if self.path else PROJECT_ROOT
        p = Path(rel)
        return p if p.is_absolute() else (base / p).resolve()

    def url_for(self, target: PageTarget) -> str:
        return target.url.format(base_url=self.base_url.rstrip("/"), demo=settings().demo_url)

    def ground_truth(self, target: PageTarget) -> dict[str, Any] | None:
        return json.loads(self.resolve(target.ground_truth).read_text()) if target.ground_truth else None


def load_app(path: str | Path) -> AppConfig:
    p = Path(path)
    data = yaml.safe_load(p.read_text())
    data["base_url"] = str(data["base_url"]).format(demo=settings().demo_url)
    data["path"] = str(p.resolve())
    return AppConfig.model_validate(data)


_ENV_NAME = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")


def env_names(steps: list[Action]) -> set[str]:
    return {n for a in steps if a.value for n in _ENV_NAME.findall(a.value)}


def env_scope(app: str | None = None) -> dict[str, set[str]]:
    """Which ${VARS} the browser may type, and into which origins: only those named in an app's own
    login steps, only on that app's own site."""
    from urllib.parse import urlsplit

    out: dict[str, set[str]] = {}
    for a in load_apps().values():
        if app is not None and a.name != app:
            continue
        for p in a.pages:
            origins = {f"{u.scheme}://{u.netloc}".lower() for u in map(urlsplit, (a.base_url, a.url_for(p)))}
            for name in env_names(p.steps):
                out.setdefault(name, set()).update(origins)
    return out


def apps_dir() -> Path:
    return Path(os.environ.get("RULESMITH_APPS", PROJECT_ROOT / "apps"))


def load_apps() -> dict[str, AppConfig]:
    out = {}
    for f in sorted(apps_dir().glob("*.y*ml")):
        app = load_app(f)
        out[app.name] = app
    return out

"""OS-aware paths, persisted settings, provider presets and the price table.

Everything the app stores lives under one directory:

    macOS    ~/Library/Application Support/ResearchOS
    Windows  %LOCALAPPDATA%\\ResearchOS
    Linux    ~/.local/share/ResearchOS

Set RESEARCHOS_DATA_DIR to relocate it (tests and portable installs do).
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import threading
from pathlib import Path
from typing import Literal

import platformdirs
from pydantic import BaseModel, Field

from . import __version__

APP_NAME = "ResearchOS"
VERSION = __version__
DEFAULT_PORT = 8787

Provider = Literal["gemini", "openai", "anthropic", "openrouter"]
Tier = Literal["lite", "reader", "workhorse", "chat", "gaps", "reasoning"]
PROVIDERS: tuple[str, ...] = ("gemini", "openai", "anthropic", "openrouter")
TIERS: tuple[str, ...] = ("lite", "reader", "workhorse", "chat", "gaps", "reasoning")


# ───────────────────────────── Paths ─────────────────────────────


def data_dir() -> Path:
    override = os.environ.get("RESEARCHOS_DATA_DIR")
    base = Path(override) if override else Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _sub(name: str) -> Path:
    p = data_dir() / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return data_dir() / "researchos.sqlite3"


def settings_path() -> Path:
    return data_dir() / "settings.json"


def graphs_dir() -> Path:
    return _sub("graphs")


def pdf_dir() -> Path:
    return _sub("pdfs")


def markdown_dir() -> Path:
    return _sub("markdown")


# ───────────────────────────── Provider presets ─────────────────────────────
#
# Lite      → abstract triage, stance checks, labels (many small calls)
# Reader    → reads every full PDF into the comparison matrix. By far the most tokens of a run, and
#             a find-and-copy task, so the presets put a cheap model here: a first run costs cents.
# Workhorse → curating reading plans, drafting notes, plain summaries and the field brief
# Chat      → the grounded chat and the study tutor. One call per message, so what it costs follows
#             how much you talk to it; it has its own setting so that a strong model elsewhere does
#             not make every question expensive.
# Gaps      → judging what is solved and what is open in a sub-problem, and checking every gap, every
#             idea and every new paper against the literature. About a hundred calls per scan.
# Reasoning → splitting a field into sub-problems, proposing ideas, the adversarial critique. A few
#             calls per run: the place for the strongest model.
#
# The presets give Chat the Reasoning model and Gaps the Workhorse model, which is what those
# tasks used before they had settings of their own.
#
# Model line-ups move fast. These are defaults only: every tier accepts any model ID, the
# Settings dialog offers the provider's live model list, and "Test" verifies a model in one call.

PRESETS: dict[str, dict] = {
    "gemini": {
        "label": "Google Gemini",
        "models": {"lite": "gemini-3.1-flash-lite", "reader": "gemini-3.1-flash-lite", "workhorse": "gemini-3.8-flash", "chat": "gemini-3.1-pro-preview", "gaps": "gemini-3.8-flash", "reasoning": "gemini-3.1-pro-preview"},
        "key_url": "https://aistudio.google.com/apikey",
        "suggestions": ["gemini-4-carbon", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"],
        "module": "google.genai",
    },
    "openai": {
        "label": "OpenAI",
        "models": {"lite": "gpt-6-luna", "reader": "gpt-6-luna", "workhorse": "gpt-6.1-terra", "chat": "gpt-6.2-sol", "gaps": "gpt-6.1-terra", "reasoning": "gpt-6.2-sol"},
        "key_url": "https://platform.openai.com/api-keys",
        "suggestions": ["gpt-6.3-astra", "gpt-5.4-mini", "gpt-5.4", "gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini", "gpt-4o"],
        "module": "openai",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "models": {"lite": "claude-haiku-5-5", "reader": "claude-haiku-5-5", "workhorse": "claude-sonnet-5-5", "chat": "claude-opus-5-5", "gaps": "claude-sonnet-5-5", "reasoning": "claude-opus-5-5"},
        "key_url": "https://platform.claude.com/settings/keys",
        "suggestions": ["claude-fable-5-2", "claude-sonnet-5", "claude-opus-5", "claude-haiku-4-5"],
        "module": "anthropic",
    },
    "openrouter": {
        "label": "OpenRouter",
        "models": {
            "lite": "google/gemini-3.1-flash-lite",
            "reader": "google/gemini-3.1-flash-lite",
            "workhorse": "anthropic/claude-sonnet-5.5",
            "chat": "anthropic/claude-opus-5.5", "gaps": "anthropic/claude-sonnet-5.5", "reasoning": "anthropic/claude-opus-5.5",
        },
        "key_url": "https://openrouter.ai/keys",
        "suggestions": ["deepseek/deepseek-r1", "qwen/qwen3-235b-a22b", "openai/gpt-6.1-terra", "google/gemini-3.8-flash"],
        "module": "openai",
    },
}

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_HEADERS = {"HTTP-Referer": "https://researchos.app", "X-Title": "ResearchOS"}

# USD per 1M tokens (input, output). Matched by longest prefix of the model ID, so dated or
# suffixed variants resolve too. OpenRouter prices are fetched live instead (see llm_client).
# Unlisted models are logged with cost 0 and flagged "unpriced" in the cost meter.
PRICING: dict[str, tuple[float, float]] = {
    # Anthropic
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4": (5.0, 25.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
    # OpenAI
    "gpt-6.3-astra": (8.0, 40.0),
    "gpt-6.2-astra": (8.0, 40.0),
    "gpt-6-astra": (10.0, 50.0),
    "gpt-6.2-sol": (2.0, 10.0),
    "gpt-6.1-sol": (2.0, 10.0),
    "gpt-6-sol": (2.0, 10.0),
    "gpt-6.1-terra": (1.0, 5.0),
    "gpt-6-luna": (0.10, 0.50),
    "gpt-5.6-sol": (5.0, 30.0),
    "gpt-5.6-terra": (2.0, 12.0),
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.5": (5.0, 30.0),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.4": (2.50, 15.0),
    "gpt-5.2": (1.75, 14.0),
    "gpt-5.1": (1.25, 10.0),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.0),
    # Gemini
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.1-pro": (2.0, 12.0),
    "gemini-3-flash": (0.50, 3.0),
    "gemini-2.5-flash-lite": (0.10, 0.40),
}


def price_for(model: str) -> tuple[float, float] | None:
    """Longest-prefix match against PRICING. Accepts 'vendor/model' IDs too."""
    name = model.split("/", 1)[-1].lower()
    best: tuple[int, tuple[float, float]] | None = None
    for prefix, price in PRICING.items():
        if name.startswith(prefix) and (best is None or len(prefix) > best[0]):
            best = (len(prefix), price)
    return best[1] if best else None


# ───────────────────────────── Settings ─────────────────────────────


class TierModels(BaseModel):
    lite: str = PRESETS["gemini"]["models"]["lite"]
    reader: str = PRESETS["gemini"]["models"]["reader"]
    workhorse: str = PRESETS["gemini"]["models"]["workhorse"]
    chat: str = PRESETS["gemini"]["models"]["chat"]
    gaps: str = PRESETS["gemini"]["models"]["gaps"]
    reasoning: str = PRESETS["gemini"]["models"]["reasoning"]


class Settings(BaseModel):
    provider: Provider = "gemini"
    models: TierModels = Field(default_factory=TierModels)
    api_keys: dict[str, str] = Field(default_factory=lambda: {p: "" for p in PROVIDERS})
    semantic_scholar_api_key: str = ""
    openalex_api_key: str = ""
    # A key the user makes at zotero.org (Settings → API Keys). The account it belongs to is filled in
    # when the key is checked; a study's links to Zotero items are kept per account.
    zotero_api_key: str = ""
    zotero_user_id: str = ""
    zotero_username: str = ""
    pdf_parser: Literal["pymupdf4llm", "marker"] = "pymupdf4llm"
    lan_enabled: bool = False
    # Devices paired over the local network: {id, name, token_hash, created_at, last_seen}. Managed by
    # core/pairing.py; never accepted from, or sent to, a client.
    devices: list[dict] = Field(default_factory=list)
    run_budget_usd: float = 2.0
    max_pdf_papers: int = 20
    # Never sent to clients.
    secret: str = Field(default_factory=lambda: secrets.token_hex(32))


_lock = threading.RLock()
_cache: Settings | None = None

MASK = "••••"


def load_settings() -> Settings:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        path = settings_path()
        settings = Settings()
        if path.exists():
            try:
                raw = json.loads(path.read_text("utf-8"))
                # Settings written before the Reader tier existed: give it the provider's cheap default
                # rather than silently inheriting another provider's model ID.
                models = raw.get("models") if isinstance(raw, dict) else None
                if isinstance(models, dict) and not models.get("reader"):
                    models["reader"] = PRESETS.get(raw.get("provider", "gemini"), PRESETS["gemini"])["models"]["reader"]
                # Settings written before Chat and Gaps had models of their own: each keeps the model its
                # tasks were using, so an upgrade changes nothing until the user chooses otherwise.
                if isinstance(models, dict):
                    preset = PRESETS.get(raw.get("provider", "gemini"), PRESETS["gemini"])["models"]
                    for tier, was in (("chat", "reasoning"), ("gaps", "workhorse")):
                        if not models.get(tier):
                            models[tier] = models.get(was) or preset[tier]
                settings = Settings.model_validate(raw)
            except Exception:
                # A corrupt file must not brick the app; keep it for inspection and start fresh.
                path.replace(path.with_suffix(".corrupt.json"))
        for p in PROVIDERS:
            settings.api_keys.setdefault(p, "")
        _cache = settings
        _write(settings)
        return settings


def _write(settings: Settings) -> None:
    path = settings_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(settings.model_dump_json(indent=2), "utf-8")
    try:
        os.chmod(tmp, 0o600)  # API keys live here; keep the file private to the user.
    except OSError:
        pass
    tmp.replace(path)


def mask(value: str) -> str:
    if not value:
        return ""
    return MASK + value[-4:] if len(value) > 8 else MASK


def update_settings(partial: dict) -> Settings:
    """Merge a partial update. Masked or missing secrets are left untouched; '' clears them."""
    global _cache
    with _lock:
        current = load_settings().model_dump()

        def secret_value(new: object, old: str) -> str:
            if new is None or not isinstance(new, str) or new.startswith(MASK):
                return old
            return new.strip()

        for key, value in partial.items():
            if key in ("secret", "devices") or key not in current:
                continue
            if key == "api_keys" and isinstance(value, dict):
                for provider, key_value in value.items():
                    if provider in PROVIDERS:
                        current["api_keys"][provider] = secret_value(key_value, current["api_keys"].get(provider, ""))
            elif key in ("semantic_scholar_api_key", "openalex_api_key"):
                current[key] = secret_value(value, current[key])
            elif key == "zotero_api_key":
                fresh = secret_value(value, current[key])
                if fresh != current[key]:  # another key may belong to another account
                    current["zotero_user_id"] = current["zotero_username"] = ""
                current[key] = fresh
            elif key == "models" and isinstance(value, dict):
                for tier in TIERS:
                    if isinstance(value.get(tier), str) and value[tier].strip():
                        current["models"][tier] = value[tier].strip()
            else:
                current[key] = value
        settings = Settings.model_validate(current)
        settings.run_budget_usd = max(0.0, float(settings.run_budget_usd))
        settings.max_pdf_papers = max(0, min(200, int(settings.max_pdf_papers)))
        _cache = settings
        _write(settings)
        return settings


def public_settings(settings: Settings) -> dict:
    """What the frontend may see: secrets masked, signing secret removed."""
    data = settings.model_dump(exclude={"secret", "devices"})
    data["api_keys"] = {p: mask(settings.api_keys.get(p, "")) for p in PROVIDERS}
    data["semantic_scholar_api_key"] = mask(settings.semantic_scholar_api_key)
    data["openalex_api_key"] = mask(settings.openalex_api_key)
    data["zotero_api_key"] = mask(settings.zotero_api_key)
    return data


def reset_cache() -> None:
    """Tests switch data directories; drop the in-memory copy."""
    global _cache
    with _lock:
        _cache = None


# ───────────────────────────── Network ─────────────────────────────


def set_devices(devices: list[dict]) -> Settings:
    """Persist the paired-device list (the only writer is core/pairing.py)."""
    global _cache
    with _lock:
        settings = load_settings().model_copy(update={"devices": devices})
        _cache = settings
        _write(settings)
        return settings


def lan_addresses() -> list[str]:
    """Best-effort list of this machine's non-loopback IPv4 addresses."""
    found: list[str] = []
    try:
        # No packet is sent; this only asks the OS which interface would route outward.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    return [ip for ip in found if not ip.startswith("127.")]

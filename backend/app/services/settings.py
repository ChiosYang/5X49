"""
Settings management for user preferences.
"""
import json
import logging
import math
import os
from contextlib import nullcontext
from datetime import datetime, timedelta

import requests
from sqlmodel import Session, select

import app.database as database
from app.canonical_models import Setting, canonical_utc_now_iso
from app.services.read_cache import sqlite_read_version

MODELS_CACHE_FILE = "data/models_cache.json"
CACHE_DURATION = timedelta(hours=24)  # Cache models for 24 hours
ARTWORK_LANGUAGES = {"metadata", "zh", "en", "none"}
TMDB_SCRAPE_CONCURRENCY_DEFAULT = 3
TMDB_SCRAPE_CONCURRENCY_MIN = 1
TMDB_SCRAPE_CONCURRENCY_MAX = 8
TMDB_API_REQUESTS_PER_SECOND_DEFAULT = 6.0
TMDB_API_REQUESTS_PER_SECOND_MIN = 1.0
TMDB_API_REQUESTS_PER_SECOND_MAX = 30.0


logger = logging.getLogger(__name__)


def _bounded_environment_number(
    name: str,
    default: int | float,
    minimum: int | float,
    maximum: int | float,
    parser,
) -> int | float:
    raw_value = os.getenv(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        value = parser(raw_value)
    except (TypeError, ValueError):
        logger.warning("Invalid %s value; using default %s", name, default)
        return default
    if (isinstance(value, float) and not math.isfinite(value)) or value < minimum or value > maximum:
        logger.warning(
            "%s must be between %s and %s; using default %s",
            name,
            minimum,
            maximum,
            default,
        )
        return default
    return value


def get_tmdb_scrape_concurrency() -> int:
    return int(
        _bounded_environment_number(
            "TMDB_SCRAPE_CONCURRENCY",
            TMDB_SCRAPE_CONCURRENCY_DEFAULT,
            TMDB_SCRAPE_CONCURRENCY_MIN,
            TMDB_SCRAPE_CONCURRENCY_MAX,
            int,
        )
    )


def get_tmdb_api_requests_per_second() -> float:
    return float(
        _bounded_environment_number(
            "TMDB_API_REQUESTS_PER_SECOND",
            TMDB_API_REQUESTS_PER_SECOND_DEFAULT,
            TMDB_API_REQUESTS_PER_SECOND_MIN,
            TMDB_API_REQUESTS_PER_SECOND_MAX,
            float,
        )
    )

def fetch_openrouter_models():
    """Fetch available models from OpenRouter API"""
    try:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            print("Warning: OPENROUTER_API_KEY not found, using cached models")
            return None
        
        # Get base URL from settings (with fallback)
        base_url = os.getenv("API_BASE_URL", "https://openrouter.ai/api/v1")
        
        response = requests.get(
            f"{base_url}/models",
            headers={
                "Authorization": f"Bearer {api_key}",
            },
            timeout=10
        )
        
        if response.status_code == 200:
            data = response.json()
            # Extract model IDs from the response
            models = [model["id"] for model in data.get("data", [])]
            
            # Cache the results
            cache_data = {
                "models": models,
                "timestamp": datetime.now().isoformat(),
            }
            os.makedirs(os.path.dirname(MODELS_CACHE_FILE), exist_ok=True)
            with open(MODELS_CACHE_FILE, 'w') as f:
                json.dump(cache_data, f, indent=2)
            
            return models
        else:
            print(f"Failed to fetch models from OpenRouter: {response.status_code}")
            return None
            
    except Exception as e:
        print(f"Error fetching models from OpenRouter: {e}")
        return None

def get_cached_models():
    """Get models from cache if available and not expired"""
    try:
        if os.path.exists(MODELS_CACHE_FILE):
            with open(MODELS_CACHE_FILE, 'r') as f:
                cache_data = json.load(f)
                
            # Check if cache is still valid
            cache_time = datetime.fromisoformat(cache_data["timestamp"])
            if datetime.now() - cache_time < CACHE_DURATION:
                return cache_data.get("models", [])
    except Exception as e:
        print(f"Error reading models cache: {e}")
    
    return None

def get_available_models(force_refresh=False):
    """Get available models, using cache if available"""
    # Try cache first unless force refresh
    if not force_refresh:
        cached = get_cached_models()
        if cached:
            return cached
    
    # Fetch fresh data
    models = fetch_openrouter_models()
    
    # If fetch failed, try cache even if expired
    if models is None:
        cached = get_cached_models()
        if cached:
            print("Using expired cache due to API fetch failure")
            return cached
        
        # Last resort: return minimal default list
        print("Warning: Using fallback model list")
        return [
            "openrouter/pony-alpha",
            "anthropic/claude-3.5-sonnet",
            "openai/gpt-4-turbo",
            "google/gemini-pro-1.5",
        ]
    
    return models

def get_default_settings(*, include_models=True):
    """Get default system settings"""
    return {
        "model_name": os.getenv("MODEL_NAME", "openrouter/pony-alpha"),
        "base_url": os.getenv("API_BASE_URL", "https://openrouter.ai/api/v1"),
        "available_models": get_available_models() if include_models else [],
        "watch_library": os.getenv("WATCH_LIBRARY", "false").lower() == "true",
        "watch_mode": os.getenv("WATCH_MODE", "events"),
        "watch_debounce_seconds": _bounded_environment_number("WATCH_DEBOUNCE_SECONDS", 5, 0, 86400, int),
        "watch_interval_seconds": _bounded_environment_number("WATCH_INTERVAL_SECONDS", 5, 1, 86400, int),
        "media_file_stable_seconds": _bounded_environment_number("MEDIA_FILE_STABLE_SECONDS", 15, 0, 86400, int),
        "auto_organize_root_videos": os.getenv("AUTO_ORGANIZE_ROOT_VIDEOS", "false").lower() == "true",
        "organize_min_confidence": float(os.getenv("ORGANIZE_MIN_CONFIDENCE", "85")),
        "organize_rename_style": os.getenv("ORGANIZE_RENAME_STYLE", "preserve_stem"),
        "scrape_require_confirmation": os.getenv("SCRAPE_REQUIRE_CONFIRMATION", "false").lower() == "true",
        "artwork_language": _normalize_artwork_language(os.getenv("ARTWORK_LANGUAGE", "metadata")),
        "missing_policy": os.getenv("MISSING_POLICY", "mark_missing"),
    }

def load_settings(*, include_models=True):
    """Load persisted preferences from the fresh Canonical database."""
    try:
        with Session(database.engine) as session:
            saved = {row.key: row.value for row in session.exec(select(Setting)).all()}
    except Exception as exc:
        logger.warning("Settings database is unavailable; using defaults: %s", type(exc).__name__)
        saved = {}
    defaults = get_default_settings(include_models=False)
    return {**defaults, **saved, "available_models": get_available_models() if include_models else []}

def save_settings(settings: dict):
    """Atomically persist preferences without storing the derived model list."""
    try:
        settings_to_save = {str(k): v for k, v in settings.items() if k != "available_models"}
        now = canonical_utc_now_iso()
        with Session(database.engine) as session:
            existing = {row.key: row for row in session.exec(select(Setting)).all()}
            for key, row in existing.items():
                if key not in {"video_health_config", "video_health_runtime"} and key not in settings_to_save:
                    session.delete(row)
            for key, value in settings_to_save.items():
                # Health control/budget/cursor have their own transactional writers.
                # A stale generic settings snapshot must never overwrite them.
                if key in {"video_health_config", "video_health_runtime"}:
                    continue
                row = existing.get(key) or Setting(key=key, value=value, updated_at=now)
                row.value = value
                row.updated_at = now
                session.add(row)
            session.commit()
        return True
    except Exception as exc:
        logger.error("Settings could not be saved: %s", type(exc).__name__)
        return False


def _update_settings_fields(changes: dict, *, remove=()):
    """Update only owned rows; never replay a stale whole-settings snapshot."""
    try:
        now = canonical_utc_now_iso()
        with Session(database.engine) as session:
            for key, value in changes.items():
                row = session.get(Setting, key) or Setting(key=key, value=value, updated_at=now)
                row.value, row.updated_at = value, now
                session.add(row)
            for key in remove:
                row = session.get(Setting, key)
                if row is not None:
                    session.delete(row)
            session.commit()
        return True
    except Exception as exc:
        logger.error("Settings fields could not be saved: %s", type(exc).__name__)
        return False

def _get_saved_tmdb_api_key():
    try:
        with Session(database.engine) as session:
            row = session.get(Setting, "tmdb_api_key")
        saved_key = row.value if row is not None else None
        return saved_key.strip() if isinstance(saved_key, str) and saved_key.strip() else None
    except Exception as exc:
        logger.warning("TMDB setting is unavailable: %s", type(exc).__name__)
        return None

def get_tmdb_api_key():
    """Get the TMDB API key from env first, then saved settings."""
    env_key = os.getenv("TMDB_API_KEY")
    if env_key:
        return env_key

    return _get_saved_tmdb_api_key()

def get_tmdb_key_status():
    """Return TMDB key status without exposing the key value."""
    if os.getenv("TMDB_API_KEY"):
        return {"configured": True, "source": "environment"}

    if _get_saved_tmdb_api_key():
        return {"configured": True, "source": "settings"}

    return {"configured": False, "source": None}

def set_tmdb_api_key(api_key: str):
    """Persist a TMDB API key in the Setting table when env does not own it."""
    if os.getenv("TMDB_API_KEY"):
        return False

    key = api_key.strip()
    return _update_settings_fields({"tmdb_api_key": key}) if key else _update_settings_fields({}, remove=("tmdb_api_key",))

def get_current_model():
    """Get currently selected model"""
    settings = load_settings(include_models=False)
    return settings.get("model_name", os.getenv("MODEL_NAME", "openrouter/pony-alpha"))

def set_current_model(model_name: str):
    """Set current model"""
    return _update_settings_fields({"model_name": model_name})

def get_base_url():
    """Get current API base URL"""
    settings = load_settings(include_models=False)
    return settings.get("base_url", os.getenv("API_BASE_URL", "https://openrouter.ai/api/v1"))

def set_base_url(base_url: str):
    """Set API base URL"""
    return _update_settings_fields({"base_url": base_url})

def refresh_models_cache():
    """Force refresh the models cache"""
    return get_available_models(force_refresh=True)

def get_media_dirs(*, session: Session | None = None) -> list[str]:
    """An explicit empty list disables media access; legacy settings still work."""
    try:
        with (Session(database.engine) if session is None else nullcontext(session)) as reader:
            # Discovery checks the configuration at every directory. Reuse a
            # value only on the same physical connection at the same version.
            # A caller-owned transaction must see its own uncommitted changes.
            version = sqlite_read_version(reader.connection()) if session is None else None
            if version is not None:
                cached = reader.connection().info.get("media_dirs")
                if cached and cached[0] == version:
                    return list(cached[1])
            roots = reader.get(Setting, "media_dirs")
            if roots is not None and isinstance(roots.value, list):
                values = [value for value in roots.value if isinstance(value, str) and value.strip()]
                if version is not None:
                    reader.connection().info["media_dirs"] = (version, tuple(values))
                return values
            legacy = reader.get(Setting, "media_dir")
        value = legacy.value if legacy is not None else None
        return [value if isinstance(value, str) and value.strip() else os.getenv("MEDIA_DIR", "/media")]
    except Exception as exc:
        logger.warning("Media settings unavailable: %s", type(exc).__name__)
        return []


def get_media_dir():
    roots = get_media_dirs()
    return roots[0] if roots else ""


def set_media_dirs(media_dirs: list[str]):
    from app.services.media_roots import normalize_roots
    roots = normalize_roots(media_dirs)
    return _update_settings_fields({"media_dirs": roots, "media_dir": roots[0] if roots else ""})


def set_media_dir(media_dir: str):
    roots = get_media_dirs()
    return set_media_dirs([media_dir, *roots[1:]])


def get_language():
    """Get language preference, 'zh' or 'en'"""
    settings = load_settings(include_models=False)
    return settings.get("language", "zh")

def set_language(language: str):
    """Set language preference"""
    if language not in ["zh", "en"]:
        language = "zh"
    return _update_settings_fields({"language": language})

def get_watch_library():
    """Return whether automatic library watching is enabled."""
    settings = load_settings(include_models=False)
    return bool(settings.get("watch_library", False))

def set_watch_library(enabled: bool):
    return _update_settings_fields({"watch_library": bool(enabled)})

def get_watch_debounce_seconds():
    settings = load_settings(include_models=False)
    return int(settings.get("watch_debounce_seconds", 5))

def get_watch_interval_seconds():
    settings = load_settings(include_models=False)
    return int(settings.get("watch_interval_seconds", 5))

def get_watch_mode():
    settings = load_settings(include_models=False)
    mode = str(settings.get("watch_mode", "events")).lower()
    return mode if mode in {"events", "polling"} else "events"

def get_media_file_stable_seconds():
    settings = load_settings(include_models=False)
    return int(settings.get("media_file_stable_seconds", 15))

def get_auto_organize_root_videos():
    settings = load_settings(include_models=False)
    return bool(settings.get("auto_organize_root_videos", False))

def set_auto_organize_root_videos(enabled: bool):
    return _update_settings_fields({"auto_organize_root_videos": bool(enabled)})

def get_scrape_require_confirmation():
    settings = load_settings(include_models=False)
    return bool(settings.get("scrape_require_confirmation", False))

def set_scrape_require_confirmation(enabled: bool):
    return _update_settings_fields({"scrape_require_confirmation": bool(enabled)})

def get_artwork_language():
    settings = load_settings(include_models=False)
    return _normalize_artwork_language(settings.get("artwork_language", "metadata"))

def set_artwork_language(language: str):
    return _update_settings_fields({"artwork_language": _normalize_artwork_language(language)})

def _normalize_artwork_language(language) -> str:
    language = str(language)
    return language if language in ARTWORK_LANGUAGES else "metadata"

def get_organize_min_confidence():
    settings = load_settings(include_models=False)
    return float(settings.get("organize_min_confidence", 85))

def get_organize_rename_style():
    settings = load_settings(include_models=False)
    style = str(settings.get("organize_rename_style", "preserve_stem"))
    return style if style in {"preserve_stem", "title_year"} else "preserve_stem"

def get_missing_policy():
    settings = load_settings(include_models=False)
    return settings.get("missing_policy", "mark_missing")

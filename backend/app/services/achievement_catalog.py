"""Offline, source-checked series rosters and factual combinations loaded from versioned JSON.

Keys identify a particular scope. Do not reuse a key for an expanded series.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlparse


CATALOG_SCHEMA_VERSION = 1
CATALOG_PATH = Path(__file__).with_name("achievement_catalog_v1.json")
TRUSTED_SOURCE_HOSTS = frozenset({
    "www.criterion.com",
    "www.paramountmovies.com",
    "www.fathomentertainment.com",
    "www.universalpicturesathome.com",
    "www.warnerbros.com",
    "www.bfi.org.uk",
    "www.starwars.com",
    "www.wikidata.org",
})

_IMDB_RE = re.compile(r"^tt\d{7,10}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_GENRE_RE = re.compile(r"^tmdb\.movie\.genre:\d+$")
_ROSTER_KEY_RE = re.compile(r"^(?:series|showcase)/[a-z0-9-]+$")
_COMBO_KEY_RE = re.compile(r"^combo/[a-z0-9-]+$")


@dataclass(frozen=True)
class Member:
    zh: str
    en: str
    year: int | None
    tmdb: int | None = None
    imdb: str | None = None
    film_id: str | None = None


@dataclass(frozen=True)
class Roster:
    key: str
    zh: str
    en: str
    version: int
    source: str
    source_url: str
    members: tuple[Member, ...]
    reviewed_on: str = "2026-12-16"


@dataclass(frozen=True)
class Combination:
    zh: str
    en: str
    country: str
    genre: str | None = None
    decade: int | None = None


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_source_url(value: str) -> str:
    parsed = urlparse(value)
    if (parsed.scheme != "https" or parsed.hostname not in TRUSTED_SOURCE_HOSTS
            or parsed.username is not None or parsed.password is not None
            or parsed.port is not None or "@" in parsed.netloc):
        raise ValueError(f"Untrusted catalog source URL: {value}")
    return value


def load_catalog(path: Path = CATALOG_PATH) -> tuple[dict[str, Roster], dict[str, Combination]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != CATALOG_SCHEMA_VERSION:
        raise ValueError(f"Unsupported achievement catalog schema: {payload.get('schema_version')}")

    rosters: dict[str, Roster] = {}
    for entry in payload.get("rosters", ()):
        key = entry["key"]
        if not _ROSTER_KEY_RE.match(key) or key in rosters:
            raise ValueError(f"Invalid or duplicate roster key: {key}")
        if not entry.get("zh") or not entry.get("en") or not entry.get("source"):
            raise ValueError(f"Missing roster display fields for {key}")
        version = entry["version"]
        if not _is_strict_int(version) or version < 1:
            raise ValueError(f"Invalid roster version for {key}")
        reviewed_on = entry["reviewed_on"]
        if not isinstance(reviewed_on, str) or not _DATE_RE.match(reviewed_on):
            raise ValueError(f"Invalid reviewed_on date for {key}: {reviewed_on}")
        try:
            date.fromisoformat(reviewed_on)
        except ValueError as exc:
            raise ValueError(f"Invalid reviewed_on calendar date for {key}: {reviewed_on}") from exc
        source_url = _validate_source_url(entry["source_url"])
        raw_members = entry.get("members", ())
        if len(raw_members) < 2:
            raise ValueError(f"Roster {key} must contain at least 2 members")
        seen_tmdb: set[int] = set()
        seen_imdb: set[str] = set()
        members = []
        for item in raw_members:
            tmdb = item.get("tmdb")
            imdb = item.get("imdb")
            year = item.get("year")
            if not _is_strict_int(tmdb) or tmdb <= 0 or tmdb in seen_tmdb:
                raise ValueError(f"Invalid or duplicate TMDB id in {key}: {tmdb}")
            if not isinstance(imdb, str) or not _IMDB_RE.match(imdb) or imdb in seen_imdb:
                raise ValueError(f"Invalid or duplicate IMDb id in {key}: {imdb}")
            if year is not None and (not _is_strict_int(year) or not (1870 <= year <= 2100)):
                raise ValueError(f"Invalid release year in {key}: {year}")
            seen_tmdb.add(tmdb)
            seen_imdb.add(imdb)
            members.append(Member(item["zh"], item["en"], year, tmdb, imdb))
        rosters[key] = Roster(
            key=key,
            zh=entry["zh"],
            en=entry["en"],
            version=version,
            source=entry["source"],
            source_url=source_url,
            members=tuple(members),
            reviewed_on=reviewed_on,
        )

    combinations: dict[str, Combination] = {}
    for entry in payload.get("combinations", ()):
        key = entry["key"]
        if not _COMBO_KEY_RE.match(key) or key in combinations:
            raise ValueError(f"Invalid or duplicate combination key: {key}")
        country = entry["country"]
        genre = entry.get("genre")
        decade = entry.get("decade")
        if not _COUNTRY_RE.match(country):
            raise ValueError(f"Invalid country code in {key}: {country}")
        if bool(genre) == bool(decade):
            raise ValueError(f"Combination {key} must define exactly one of genre or decade")
        if genre is not None and not _GENRE_RE.match(genre):
            raise ValueError(f"Invalid genre key in {key}: {genre}")
        if decade is not None and (not _is_strict_int(decade) or decade < 1870 or decade % 10 != 0):
            raise ValueError(f"Invalid decade in {key}: {decade}")
        combinations[key] = Combination(entry["zh"], entry["en"], country, genre=genre, decade=decade)

    return rosters, combinations


ROSTERS, COMBINATIONS = load_catalog()

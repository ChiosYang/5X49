"""Deterministic V1 rules over accepted local film facts, independent of display names."""
from __future__ import annotations

from dataclasses import dataclass, field


RULE_VERSION = 1
# Wikidata P4985 (TMDB person ID): Q55431, Q25191, Q853.
DIRECTORS = {"A03": "12453", "A04": "525", "A05": "8452"}
REGIONS = {"A07": {"JP"}, "A08": {"FR"}, "A09": {"DK", "FI", "IS", "NO", "SE"}}


@dataclass(frozen=True)
class Badge:
    group: str
    rarity: str
    goal: int


BADGES = {
    "A01": Badge("milestones", "common", 1),
    "A02": Badge("milestones", "legendary", 100),
    "A03": Badge("directors", "epic", 5),
    "A04": Badge("directors", "legendary", 5),
    "A05": Badge("directors", "epic", 5),
    "A06": Badge("world", "rare", 30),
    "A07": Badge("world", "rare", 20),
    "A08": Badge("world", "epic", 20),
    "A09": Badge("world", "rare", 10),
    "A10": Badge("history", "common", 1),
    "A11": Badge("connections", "epic", 1),
    "A12": Badge("hidden", "masterpiece", 5),
}


@dataclass
class FilmFacts:
    id: str
    year: int | None
    views: int = 0
    countries: set[str] = field(default_factory=set)
    directors: set[str] = field(default_factory=set)
    title: str | None = None
    genres: dict[str, str] = field(default_factory=dict)
    matched: bool = True
    rating: int | None = None

    def add_fact(self, dimension: str, key: str, source: dict) -> None:
        if dimension == "country":
            self.countries.add(key)
        elif dimension == "person" and "director" in source.get("roles", ()):
            self.directors.add(key)

    def badges(self, identities: dict[str, str]) -> set[str]:
        result = {"A01", "A02"}
        if self.year is not None and 1870 <= self.year < 1928:
            result.add("A10")
        result.update(key for key, person in identities.items() if person in self.directors)
        if self.countries:
            result.add("A06")
            result.update(key for key, codes in REGIONS.items() if self.countries & codes)
        return result


class Progress:
    def __init__(self, watched: dict[str, FilmFacts], identities: dict[str, str], has_path: bool,
                 first_rewatch: str | None = None):
        self.watched = watched
        self.contributors: dict[str, list[str]] = {key: [] for key in BADGES}
        self.countries: set[str] = set()
        for film in watched.values():
            self.countries.update(film.countries)
            for key in film.badges(identities):
                self.contributors[key].append(film.id)
        # Keep the original qualifying film while it still qualifies. Its count
        # and the evidence poster must always refer to the same film.
        self.rewatch = (first_rewatch if first_rewatch and first_rewatch in watched
                        and watched[first_rewatch].views >= BADGES["A12"].goal
                        else min(watched, key=lambda f: (-watched[f].views, f), default=None))
        if self.rewatch:
            self.contributors["A12"].append(self.rewatch)
        self.counts = {k: len(ids) for k, ids in self.contributors.items()}
        self.counts.update(A06=len(self.countries), A11=int(has_path),
                           A12=watched[self.rewatch].views if self.rewatch else 0)

    def unlocked(self, key: str) -> bool:
        return self.counts[key] >= BADGES[key].goal

    def crossed(self, key: str, film_id: str) -> bool:
        """Was this specific viewing necessary to cross the threshold now?"""
        film = self.watched.get(film_id)
        if not film or not self.unlocked(key):
            return False
        if key == "A12":
            return film.views == BADGES[key].goal and not any(
                other.views >= film.views for other in self.watched.values() if other.id != film_id
            )
        if film.views != 1 or film_id not in self.contributors[key]:
            return False
        if key == "A06":
            previous = {code for other in self.watched.values() if other.id != film_id for code in other.countries}
            return len(previous) < BADGES[key].goal
        return self.counts[key] == BADGES[key].goal

    def candidates(self, available: dict[str, FilmFacts], identities: dict[str, str]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {key: [] for key in BADGES}
        for film in available.values():
            if film.id in self.watched:
                result["A12"].append(film.id)
                continue
            for key in film.badges(identities):
                if key != "A06" or film.countries - self.countries:
                    result[key].append(film.id)
        result["A06"].sort(key=lambda fid: -len(available[fid].countries - self.countries))
        result["A12"].sort(key=lambda fid: -self.watched[fid].views)
        return result

    def recommend(self, candidates: dict[str, list[str]]) -> str | None:
        eligible = [k for k in BADGES if not self.unlocked(k) and k != "A12" and candidates[k]]
        return min(eligible, default=None, key=lambda key: (
            BADGES[key].goal - self.counts[key] != 1,
            -self.counts[key] / BADGES[key].goal,
            key,
        ))

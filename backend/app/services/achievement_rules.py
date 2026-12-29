"""Deterministic classic rules over accepted local film facts, independent of display names."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field


RULE_VERSION = 1
# Wikidata P4985 (TMDB person ID): Q55431, Q25191, Q853.
DIRECTORS = {"A03": "12453", "A04": "525", "A05": "8452"}
REGIONS = {"A07": {"JP"}, "A08": {"FR"}, "A09": {"DK", "FI", "IS", "NO", "SE"}}
COUNTRY_COUNT_BADGES = {"A06", "A16"}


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
    # Batch 2: lower-threshold milestones and 5X49 diary/genealogy memory badges.
    "A13": Badge("milestones", "common", 10),
    "A14": Badge("milestones", "rare", 50),
    "A15": Badge("directors", "common", 3),
    "A16": Badge("world", "common", 5),
    "A17": Badge("milestones", "rare", 10),
    "A18": Badge("history", "epic", 1),
    "A19": Badge("connections", "epic", 1),
    "A20": Badge("history", "rare", 5),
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
        result = {"A01", "A02", "A13", "A14"}
        if self.year is not None and 1870 <= self.year < 1928:
            result.add("A10")
        if self.year is not None and 1870 <= self.year < 1960:
            result.add("A20")
        result.update(key for key, person in identities.items() if person in self.directors)
        if self.countries:
            result.update(COUNTRY_COUNT_BADGES)
            result.update(key for key, codes in REGIONS.items() if self.countries & codes)
        return result


class Progress:
    def __init__(
        self,
        watched: dict[str, FilmFacts],
        identities: dict[str, str],
        has_path: bool,
        first_rewatch: str | None = None,
        *,
        trusted_directors: set[str] | None = None,
        locked_auteur_director: str | None = None,
        first_auteur_film: str | None = None,
        reviewed_films: set[str] | None = None,
        long_gap_films: set[str] | None = None,
        echo_pairs: list[tuple[str, str]] | None = None,
        echo_candidates: list[str] | None = None,
        long_gap_candidates: list[str] | None = None,
    ):
        self.watched = watched
        self.contributors: dict[str, list[str]] = {key: [] for key in BADGES}
        self.countries: set[str] = set()
        self.trusted_directors: set[str] = (
            set(trusted_directors) if trusted_directors is not None else set(identities.values())
        )
        self.director_films: dict[str, list[str]] = defaultdict(list)

        for film in watched.values():
            self.countries.update(film.countries)
            for key in film.badges(identities):
                self.contributors[key].append(film.id)
            for pid in film.directors:
                if pid in self.trusted_directors:
                    self.director_films[pid].append(film.id)

        # Keep the original qualifying film while it still qualifies. Its count
        # and the evidence poster must always refer to the same film.
        self.rewatch = (
            first_rewatch
            if first_rewatch and first_rewatch in watched
            and watched[first_rewatch].views >= BADGES["A12"].goal
            else min(watched, key=lambda f: (-watched[f].views, f), default=None)
        )
        if self.rewatch:
            self.contributors["A12"].append(self.rewatch)

        # A15: keep the persisted qualifying director while still trusted and qualifying.
        auteur_goal = BADGES["A15"].goal
        locked_director = None
        if (
            locked_auteur_director
            and locked_auteur_director in self.trusted_directors
            and len(self.director_films[locked_auteur_director]) >= auteur_goal
        ):
            locked_director = locked_auteur_director
        elif first_auteur_film and first_auteur_film in watched:
            locked_candidates = sorted(
                pid for pid in watched[first_auteur_film].directors
                if pid in self.trusted_directors and len(self.director_films[pid]) >= auteur_goal
            )
            if locked_candidates:
                locked_director = locked_candidates[0]
        self.auteur_director = locked_director or min(
            self.director_films,
            key=lambda pid: (-len(self.director_films[pid]), pid),
            default=None,
        )
        if self.auteur_director:
            self.contributors["A15"].extend(self.director_films[self.auteur_director])

        # A17: distinct watched films with at least one non-empty confirmed review note.
        self.reviewed_films = {fid for fid in (reviewed_films or ()) if fid in watched}
        self.contributors["A17"] = [fid for fid in watched if fid in self.reviewed_films]

        # A18: distinct watched films rewatched at least 365 days apart.
        self.long_gap_films = {fid for fid in (long_gap_films or ()) if fid in watched}
        self.contributors["A18"] = [fid for fid in watched if fid in self.long_gap_films]
        self._long_gap_candidates = list(long_gap_candidates or ())

        # A19: watched film pairs connected by a visible factual or user-reviewed genealogy edge.
        self.echo_pairs = [
            (a, b) for a, b in (echo_pairs or ())
            if a != b and a in watched and b in watched
        ]
        echo_set = {fid for pair in self.echo_pairs for fid in pair}
        self.contributors["A19"] = [fid for fid in watched if fid in echo_set]
        self._echo_candidates = list(echo_candidates or ())

        self.counts = {k: len(ids) for k, ids in self.contributors.items()}
        self.counts.update(
            A06=len(self.countries),
            A11=int(has_path),
            A12=watched[self.rewatch].views if self.rewatch else 0,
            A16=len(self.countries),
            A19=1 if self.echo_pairs else 0,
        )

    def unlocked(self, key: str) -> bool:
        return self.counts[key] >= BADGES[key].goal

    def auteur_crossing_director(self, film_id: str) -> str | None:
        """Return the trusted director who crossed A15 on film_id, if this viewing uniquely crossed the threshold."""
        film = self.watched.get(film_id)
        if not film or film.views != 1 or not self.unlocked("A15"):
            return None
        goal = BADGES["A15"].goal
        hit = sorted(
            pid for pid in film.directors
            if pid in self.trusted_directors and len(self.director_films[pid]) == goal
        )
        if not hit:
            return None
        for pid, fids in self.director_films.items():
            before = len(fids) - (1 if film_id in fids else 0)
            if before >= goal:
                return None
        return hit[0]

    def crossed(
        self,
        key: str,
        film_id: str,
        *,
        reviewed_newly: bool = False,
        long_gap_newly: bool = False,
    ) -> bool:
        """Was this specific viewing write necessary to cross the threshold now?"""
        film = self.watched.get(film_id)
        if not film or not self.unlocked(key):
            return False
        if key == "A12":
            return film.views == BADGES[key].goal and not any(
                other.views >= film.views for other in self.watched.values() if other.id != film_id
            )
        if key == "A17":
            return self.counts["A17"] == BADGES["A17"].goal and film_id in self.reviewed_films and reviewed_newly
        if key == "A18":
            return self.counts["A18"] == BADGES["A18"].goal and film_id in self.long_gap_films and long_gap_newly
        if film.views != 1:
            return False
        if key == "A15":
            return self.auteur_crossing_director(film_id) is not None
        if key == "A19":
            return bool(self.echo_pairs) and all(film_id in pair for pair in self.echo_pairs)
        if film_id not in self.contributors[key]:
            return False
        if key in COUNTRY_COUNT_BADGES:
            previous = {code for other in self.watched.values() if other.id != film_id for code in other.countries}
            return len(previous) < BADGES[key].goal
        return self.counts[key] == BADGES[key].goal

    def candidates(self, available: dict[str, FilmFacts], identities: dict[str, str]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {key: [] for key in BADGES}
        unwatched_by_director: dict[str, list[str]] = defaultdict(list)

        for film in available.values():
            if film.id in self.watched:
                result["A12"].append(film.id)
                if film.id not in self.reviewed_films:
                    result["A17"].append(film.id)
                continue
            for key in film.badges(identities):
                if key not in COUNTRY_COUNT_BADGES or film.countries - self.countries:
                    result[key].append(film.id)
            for pid in film.directors:
                if pid in self.trusted_directors:
                    unwatched_by_director[pid].append(film.id)

        for key in COUNTRY_COUNT_BADGES:
            result[key].sort(key=lambda fid: -len(available[fid].countries - self.countries))
        result["A12"].sort(key=lambda fid: -self.watched[fid].views)

        # A15: prioritize trusted directors who can actually reach 3 films, closest to 3 first.
        auteur_goal = BADGES["A15"].goal
        viable_directors = [
            pid for pid, fids in unwatched_by_director.items()
            if len(self.director_films.get(pid, ())) + len(fids) >= auteur_goal
        ]
        viable_directors.sort(key=lambda pid: (-len(self.director_films.get(pid, ())), -len(unwatched_by_director[pid]), pid))
        seen_a15: set[str] = set()
        for pid in viable_directors:
            for fid in unwatched_by_director[pid]:
                if fid not in seen_a15:
                    seen_a15.add(fid)
                    result["A15"].append(fid)

        # A17: prioritize already-watched films without notes, then unwatched films so reachability is exact.
        result["A17"].extend(fid for fid in available if fid not in self.watched)

        # A18: watched available films old enough to trigger a 1-year rewatch gap.
        result["A18"] = [
            fid for fid in self._long_gap_candidates
            if fid in available and fid in self.watched and fid not in self.long_gap_films
        ]

        # A19: unwatched available films directly linked by a visible genealogy edge to a watched film.
        result["A19"] = [
            fid for fid in self._echo_candidates
            if fid in available and fid not in self.watched
        ]
        return result

    def reachable(self, key: str, available: dict[str, FilmFacts], candidates: dict[str, list[str]]) -> bool:
        if self.unlocked(key):
            return True
        picks = candidates[key]
        if not picks:
            return False
        goal = BADGES[key].goal
        if key in COUNTRY_COUNT_BADGES:
            covered = set(self.countries)
            for fid in picks:
                covered.update(available[fid].countries)
            return len(covered) >= goal
        if key == "A15":
            unwatched_by_director: dict[str, int] = defaultdict(int)
            for fid in picks:
                for pid in available[fid].directors:
                    if pid in self.trusted_directors:
                        unwatched_by_director[pid] += 1
            return any(len(self.director_films.get(pid, ())) + add >= goal for pid, add in unwatched_by_director.items())
        return self.counts[key] + len(picks) >= goal

    def recommend(self, candidates: dict[str, list[str]], available: dict[str, FilmFacts] | None = None) -> str | None:
        # Rewatch and diary-note badges (A12, A17, A18) target already-watched films;
        # the hero pick always suggests an unwatched film for tonight.
        eligible = [
            k for k in BADGES
            if not self.unlocked(k) and k not in ("A12", "A17", "A18") and candidates[k]
            and (available is None or self.reachable(k, available, candidates))
        ]
        return min(eligible, default=None, key=lambda key: (
            BADGES[key].goal - self.counts[key] != 1,
            -self.counts[key] / BADGES[key].goal,
            key,
        ))

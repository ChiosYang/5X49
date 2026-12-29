"""Deterministic local achievement rules. Labels, artwork and translations never affect eligibility."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property

from app.services.achievement_catalog import COMBINATIONS
from app.services.achievement_rules import FilmFacts


SIGNATURE_GOAL = 49
SIGNATURE_ERAS = 5
MILESTONE_KINDS = frozenset({"director", "country", "genre", "decade", "combo", "eras"})
FILM_MILESTONE_TIERS = (3, 5, 8, 10, 20, 30, 50)
ERA_MILESTONE_TIERS = (3, 5, 10)


def next_milestone_goal(kind: str, current_goal: int) -> int | None:
    if kind not in MILESTONE_KINDS:
        return None
    tiers = ERA_MILESTONE_TIERS if kind == "eras" else FILM_MILESTONE_TIERS
    for tier in tiers:
        if tier > current_goal:
            return tier
    return None


def goal_for(kind: str, size: int) -> int | None:
    minimum = {"director": 3, "eras": 3, "country": 8, "genre": 8, "decade": 8, "combo": 5}
    if kind not in minimum or size < minimum[kind]:
        return None
    bands = ((10, 10), (5, 5), (3, 3)) if kind == "eras" else ((30, 20), (15, 10), (10, 8), (5, 5), (3, 3))
    for minimum, goal in bands:
        if size >= minimum:
            return goal
    return None


@dataclass
class Topic:
    key: str
    label: str
    # Normal topics use the Film ID as their unit. Each era has many Films but only one unit.
    available: dict[str, str] = field(default_factory=dict)
    watched: dict[str, str] = field(default_factory=dict)
    required: int | None = None

    @property
    def kind(self) -> str:
        return self.key.split("/", 1)[0]

    @cached_property
    def size(self) -> int:
        if self.required or self.kind == "signature":
            return len(self.available.keys() | self.watched.keys())
        return len(set(self.available.values())) if self.kind == "eras" else len(self.available)

    @cached_property
    def goal(self) -> int | None:
        if self.required:
            return self.required if self.size == self.required else None
        if self.kind == "signature":
            return SIGNATURE_GOAL if self.reachable(SIGNATURE_GOAL) else None
        return goal_for(self.kind, self.size)

    @cached_property
    def covered(self) -> set[str]:
        return set(self.watched.values()) - {""}

    @property
    def count(self) -> int:
        return len(self.covered) if self.kind == "eras" else len(self.watched)

    def new_era(self, fid: str) -> bool:
        return bool(self.available[fid]) and self.available[fid] not in self.covered

    @cached_property
    def next_ids(self) -> list[str]:
        if self.kind == "signature":
            choices = [fid for fid in self.available if fid not in self.watched]
            if len(self.covered) >= SIGNATURE_ERAS:
                return choices
            new_eras = [fid for fid in choices if self.new_era(fid)]
            if self.count >= SIGNATURE_GOAL:
                return new_eras
            return new_eras + [fid for fid in choices if not self.new_era(fid)]
        return [fid for fid, unit in self.available.items() if fid not in self.watched and unit not in self.covered]

    @cached_property
    def outside(self) -> int:
        return sum(fid not in self.available for fid in self.watched)

    @cached_property
    def options(self) -> int:
        return len({self.available[fid] for fid in self.next_ids}) if self.kind == "eras" else len(self.next_ids)

    def remaining(self, goal: int) -> int:
        eras = SIGNATURE_ERAS - len(self.covered) if self.kind == "signature" else 0
        return max(goal - self.count, eras, 0)

    def done(self, goal: int) -> bool:
        return self.remaining(goal) == 0

    def progress(self, goal: int) -> float:
        ratio = min(1, self.count / goal)
        return min(ratio, len(self.covered) / SIGNATURE_ERAS) if self.kind == "signature" else ratio

    def reachable(self, goal: int) -> bool:
        if self.kind == "signature":
            possible = self.covered | {era for fid, era in self.available.items() if era and fid not in self.watched}
            return self.size >= goal and len(possible) >= SIGNATURE_ERAS
        return self.count + self.options >= goal

    def signature(self, goal: int) -> tuple:
        unit = self.kind if self.kind in ("eras", "signature") else "film"
        return unit, goal, frozenset(self.available), frozenset(self.watched)

    def eligible(self, directors: set[str]) -> bool:
        if self.kind == "director":
            return self.key.split("/", 1)[1] in directors
        return self.key not in {"country/JP", "country/FR"}

    def crossed(self, film_id: str, goal: int) -> bool:
        if self.kind == "signature":
            if film_id not in self.watched or not self.done(goal):
                return False
            era = self.watched[film_id]
            return self.count == goal or (bool(era) and len(self.covered) == SIGNATURE_ERAS
                                          and list(self.watched.values()).count(era) == 1)
        if self.count != goal or film_id not in self.watched:
            return False
        unit = self.watched[film_id]
        return self.kind != "eras" or sum(value == unit for value in self.watched.values()) == 1


def memberships(film: FilmFacts, genres: dict[str, str] | None = None):
    for person in film.directors:
        yield f"director/{person}", "", film.id
    for code in film.countries:
        yield f"country/{code}", code, film.id
    for key, label in film.genres.items():
        yield f"genre/{key}", label, film.id
    for key, combo in COMBINATIONS.items():
        if combo.country not in film.countries:
            continue
        if combo.genre and genres and genres.get(combo.genre) in film.genres:
            yield key, combo.zh, film.id
        if combo.decade and film.year and combo.decade <= film.year < combo.decade + 10:
            yield key, combo.zh, film.id
    decade = ""
    if film.year is not None and 1870 <= film.year <= 9999:
        decade = str(film.year // 10 * 10)
        yield f"decade/{decade}", decade, film.id
        yield "eras/all", "", decade
    yield "signature/5x49", "5X49", decade


def collect_topics(available: dict[str, FilmFacts], watched: dict[str, FilmFacts],
                   genres: dict[str, str] | None = None) -> dict[str, Topic]:
    topics: dict[str, Topic] = {}
    for is_seen, films in ((False, available), (True, watched)):
        for film in films.values():
            if not is_seen and not film.matched:
                continue
            for key, label, unit in memberships(film, genres):
                if key not in topics:
                    topics[key] = Topic(key, label)
                topic = topics[key]
                dest = topic.watched if is_seen else topic.available
                dest[film.id] = unit
    return topics


@dataclass
class Selection:
    active: list[Topic]
    history: list[Topic]
    suggestions: list[Topic]


def _fill(pool: list[Topic], counts: Counter, limit: int, per_kind: int) -> list[Topic]:
    selected = {}
    for bound in (1, per_kind):
        for topic in pool:
            if counts.total() >= limit:
                return list(selected.values())
            if counts[topic.kind] < bound and topic.key not in selected:
                selected[topic.key] = topic
                counts[topic.kind] += 1
    return list(selected.values())


def select_topics(topics: dict[str, Topic], directors: set[str], published: dict[str, int],
                  shelved: set[str], history_used: int) -> Selection:
    """Choose only new entries. Never change or evict an existing target."""
    counts, seen = Counter(), set()
    for key, goal in published.items():
        topic = topics.get(key)
        if not topic or not topic.eligible(directors):
            continue
        seen.add(topic.signature(goal))
        if key not in shelved and not topic.done(goal) and topic.reachable(goal):
            counts[topic.kind] += 1
    active, history = [], []
    precedence = ("series", "showcase", "combo", "signature", "director", "country", "genre", "decade", "eras")
    candidates = (t for t in topics.values() if t.key not in published and t.goal and t.eligible(directors))
    for topic in sorted(candidates, key=lambda t: (precedence.index(t.kind), t.key)):
        signature = topic.signature(topic.goal)
        if signature in seen:
            continue
        seen.add(signature)
        if topic.done(topic.goal):
            history.append(topic)
        elif topic.reachable(topic.goal):
            active.append(topic)
    active.sort(key=lambda t: (t.remaining(t.goal) != 1, -t.progress(t.goal), -t.options, t.key))
    history.sort(key=lambda t: (-t.count, t.key))
    current = _fill(active, counts, 6, 2)
    past = _fill(history, Counter(), 3 - history_used, 3)
    chosen = {t.key for t in current + past}
    return Selection(current, past, [t for t in active + history if t.key not in chosen])

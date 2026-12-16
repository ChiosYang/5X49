"""Deterministic local achievement rules. Labels, artwork and translations never affect eligibility."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property

from app.services.achievement_rules import FilmFacts


def goal_for(kind: str, size: int) -> int | None:
    if kind not in ("director", "eras") and (kind not in ("country", "genre", "decade") or size < 8):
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

    @property
    def kind(self) -> str:
        return self.key.split("/", 1)[0]

    @cached_property
    def size(self) -> int:
        return len(set(self.available.values())) if self.kind == "eras" else len(self.available)

    @cached_property
    def goal(self) -> int | None:
        return goal_for(self.kind, self.size)

    @cached_property
    def covered(self) -> set[str]:
        return set(self.watched.values())

    @property
    def count(self) -> int:
        return len(self.covered) if self.kind == "eras" else len(self.watched)

    @cached_property
    def next_ids(self) -> list[str]:
        return [fid for fid, unit in self.available.items() if fid not in self.watched and unit not in self.covered]

    @cached_property
    def outside(self) -> int:
        return sum(fid not in self.available for fid in self.watched)

    @cached_property
    def options(self) -> int:
        return len({self.available[fid] for fid in self.next_ids}) if self.kind == "eras" else len(self.next_ids)

    def reachable(self, goal: int) -> bool:
        return self.count + self.options >= goal

    def signature(self, goal: int) -> tuple:
        return self.kind == "eras", goal, frozenset(self.available), frozenset(self.watched)

    def eligible(self, directors: set[str]) -> bool:
        if self.kind == "director":
            return self.key.split("/", 1)[1] in directors
        return self.key not in {"country/JP", "country/FR"}

    def crossed(self, film_id: str, goal: int) -> bool:
        if self.count != goal or film_id not in self.watched:
            return False
        unit = self.watched[film_id]
        return self.kind != "eras" or sum(value == unit for value in self.watched.values()) == 1


def memberships(film: FilmFacts):
    for person in film.directors:
        yield f"director/{person}", "", film.id
    for code in film.countries:
        yield f"country/{code}", code, film.id
    for key, label in film.genres.items():
        yield f"genre/{key}", label, film.id
    if film.year is not None and 1870 <= film.year <= 9999:
        decade = str(film.year // 10 * 10)
        yield f"decade/{decade}", decade, film.id
        yield "eras/all", "", decade


def collect_topics(available: dict[str, FilmFacts], watched: dict[str, FilmFacts]) -> dict[str, Topic]:
    topics: dict[str, Topic] = {}
    for is_seen, films in ((False, available), (True, watched)):
        for film in films.values():
            if not is_seen and not film.matched:
                continue
            for key, label, unit in memberships(film):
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
        if key not in shelved and topic.count < goal and topic.reachable(goal):
            counts[topic.kind] += 1
    active, history = [], []
    precedence = ("director", "country", "genre", "decade", "eras")
    candidates = (t for t in topics.values() if t.key not in published and t.goal and t.eligible(directors))
    for topic in sorted(candidates, key=lambda t: (precedence.index(t.kind), t.key)):
        signature = topic.signature(topic.goal)
        if signature in seen:
            continue
        seen.add(signature)
        if topic.count >= topic.goal:
            history.append(topic)
        elif topic.reachable(topic.goal):
            active.append(topic)
    active.sort(key=lambda t: (t.goal - t.count != 1, -t.count / t.goal, -t.options, t.key))
    history.sort(key=lambda t: (-t.count, t.key))
    current = _fill(active, counts, 6, 2)
    past = _fill(history, Counter(), 3 - history_used, 3)
    chosen = {t.key for t in current + past}
    return Selection(current, past, [t for t in active + history if t.key not in chosen])

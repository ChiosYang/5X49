"""Cinema DNA can rank existing options, never publish a rule or grant an award."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction

from app.services.achievement_rules import FilmFacts
from app.services.cinema_dna import CATEGORY_MIN_RATED, GLOBAL_MIN_RATED
from app.services.library_achievement_rules import Topic


@dataclass(frozen=True)
class Preference:
    dimension: str
    label: str
    count: int
    average: Fraction

    def reason(self) -> dict:
        # The Cinema DNA page uses Intl.NumberFormat (ties away from zero).
        tenths = int(self.average * 10 + Fraction(1, 2))
        return {"reason": "preference", "dimension": self.dimension, "label": self.label,
                "rated_count": self.count, "average": tenths / 10}


def _categories(film: FilmFacts):
    for code in film.countries:
        yield f"country/{code}", code
    for key, label in film.genres.items():
        yield f"genre/{key}", label
    if film.year is not None and 1870 <= film.year <= 9999:
        decade = str(film.year // 10 * 10)
        yield f"decade/{decade}", decade
    # FilmFacts.directors contains directing credits only. Never infer from acting.
    for pid in film.directors:
        yield f"director/{pid}", ""


def preferences(watched: dict[str, FilmFacts], directors: dict[str, str]) -> dict[str, Preference]:
    rated = [f for f in watched.values() if f.rating is not None]
    if len(rated) < GLOBAL_MIN_RATED:
        return {}
    counts, sums, labels = Counter(), Counter(), {}
    for film in rated:
        for key, label in _categories(film):
            counts[key] += 1
            sums[key] += film.rating
            labels[key] = label or directors.get(key.split("/", 1)[1])
    result = {}
    for key, count in counts.items():
        if count >= CATEGORY_MIN_RATED and labels[key]:
            mean = Fraction(sums[key], count)
            result[key] = Preference(key.split("/", 1)[0], labels[key], count, mean)
    return result


def film_preference(scores: dict[str, Preference], film: FilmFacts, subject: str | None = None) -> Preference | None:
    if not scores:
        return None
    # A category shared by definition cannot distinguish films within this topic.
    best = max((key for key, _ in _categories(film) if key != subject and key in scores),
               key=lambda k: (scores[k].average, scores[k].count, k), default=None)
    return scores.get(best)


def rank(score: Preference | None):
    # Missing evidence is neutral. A low average must not become a positive endorsement.
    return score.average if score else 3


def alternative(topics: dict[str, Topic], primary: str, primary_choices: list[str]) -> dict | None:
    """Measure exposure strictly inside the current local library, never across offline history."""
    pool = []
    choices = set(primary_choices)
    for key, topic in topics.items():
        if key == primary or topic.kind in ("eras", "signature") or len(topic.available) < 3:
            continue
        size = len(topic.available)
        seen = topic.count - topic.outside
        if seen * 3 <= size and choices != set(topic.next_ids):
            pool.append((Fraction(seen, size), -size, topic.key, key, seen))
    if not pool:
        return None
    _, negative_size, _, key, seen = min(pool)
    return {"id": key, "available": -negative_size, "watched": seen}

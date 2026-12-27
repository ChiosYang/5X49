"""The existing literal parser, identity and SQL services on an explicit database.

This bridge has no model, credential lookup or new search index. Its database
dependency keeps public evaluation instances separate from the user's canonical
service, without monkey-patching a process-global engine.
"""
import re
from pydantic import ValidationError
from sqlmodel import Session, select

from app.canonical_models import FilmSearchReadModel, LibraryFilmReadModel
from app.contracts.bound_search_plan import SearchPlan, SearchPerson
from app.contracts.structured_metadata import normalize_metadata_text
from app.services.ask import AskService
from app.services.discovery_search import keyword_text, local_plan, remaining, unsupported_reason
from app.services.search_execution import SearchPlanExecutor
from app.services.search_rules import is_extended_request, parse_extended
from app.services.semantic_search import _safe
from app.services.search_literals import bind_literal


class LocalSearch:
    def __init__(self, engine):
        self.engine = engine
        self.executor = SearchPlanExecutor(engine)

    @staticmethod
    def _visible_search_ids():
        # Test visibility on matches so a miss only scans the narrow search
        # table, without walking every full library card first.
        film, search = LibraryFilmReadModel, FilmSearchReadModel
        visible = select(film.film_id).where(film.film_id == search.film_id, film.visible.is_(True))
        return select(search.film_id).where(visible.exists())

    def _exact_title_ids(self, text):
        term = normalize_metadata_text(text)
        return self._visible_search_ids().where(
            FilmSearchReadModel.exact_titles.contains("\n" + term + "\n", autoescape=True))

    def _candidate_ids(self, title):
        return self._exact_title_ids(keyword_text(title)).order_by(FilmSearchReadModel.film_id).limit(9)

    def reference_candidates(self, title):
        matches = self._candidate_ids(title)
        with Session(self.engine) as session:
            film = LibraryFilmReadModel
            rows = session.exec(select(film.film_id, film.payload, film.release_year).where(
                film.film_id.in_(matches)).order_by(film.film_id))
            return [{"key": key, "label": payload.get("title", ""), "year": year}
                    for key, payload, year in rows]

    def has_literal_identity(self, text):
        with Session(self.engine) as session:
            exact = session.exec(self._exact_title_ids(text).limit(1)).first()
            return bool(exact) or AskService._people(session, text, exact_only=True)[1]

    def has_keyword_matches(self, text):
        """Existing literal projection evidence, not inferred semantic relevance."""
        term = normalize_metadata_text(text)
        if not term or len(term) > 200:
            return False
        with Session(self.engine) as session:
            return session.exec(self._visible_search_ids().where(
                FilmSearchReadModel.search_text.contains(term, autoescape=True)).limit(1)).first() is not None

    def known_literal(self, text):
        binding = self.literal_binding(text)
        return binding is not None and binding.keyword is not None

    def literal_binding(self, text):
        # Binding needs only visible identities and their ambiguity. Leave
        # titles, years and the full film payload to reference disambiguation.
        with Session(self.engine) as session:
            def lookup(title):
                return [{"key": key} for key in session.exec(self._candidate_ids(title))]

            def known_person(name):
                return AskService._people(session, name, exact_only=True)[1]

            return bind_literal(text, lookup, known_person)

    def title_mentions(self, text):
        """Literal aliases only; no fuzzy match or name-based identity merge."""
        with Session(self.engine) as session:
            rows = session.exec(select(FilmSearchReadModel.exact_titles).join(LibraryFilmReadModel,
                FilmSearchReadModel.film_id == LibraryFilmReadModel.film_id).where(
                LibraryFilmReadModel.visible.is_(True)))
            aliases = {alias for titles in rows for alias in titles.split("\n") if 0 < len(alias) <= len(text)}
        matches = []
        ascii_text = text.lower() if text.isascii() else None
        for alias in aliases:
            if ascii_text is not None and alias.isascii() and alias.lower() not in ascii_text:
                continue
            boundary = (r"(?<!\w)" + re.escape(alias) + r"(?!\w)") if alias.isascii() else re.escape(alias)
            for match in re.finditer(boundary, text, re.I):
                matches.append({"title": text[match.start():match.end()], "start": match.start(), "end": match.end()})
        matches.sort(key=lambda row: (-(row["end"] - row["start"]), row["start"], row["title"]))
        selected = []
        for row in matches:
            if not any(row["start"] < old["end"] and old["start"] < row["end"] for old in selected):
                selected.append(row)
        return sorted(selected, key=lambda row: row["start"])

    def literal_request(self, text):
        binding = self.literal_binding(text)
        if binding is None:
            return None
        if binding.issue:
            return self.state("clarify", binding.issue)
        if binding.keyword is not None:
            return {**self.state("keyword"), "keyword_query": binding.keyword}
        return self.executor.query(binding.plan)

    @staticmethod
    def state(status, reason=None):
        return {"version": "discovery.v2", "status": status, "reason": reason, "source": "local",
                "plan": None, "person_id": None, "people_ids": {}, "constraints": [], "issues": [], "results": None}

    def interpret(self, question):
        _safe(question, 600)
        literal = self.literal_request(question)
        if literal is not None:
            return literal
        if is_extended_request(question):
            plan, leftover, issue = parse_extended(question)
            if plan is not None and not leftover and not issue:
                return self.executor.query(plan)
            return self.state("unsupported", issue or "incomplete_request")
        values, text, issue = local_plan(question)
        reason = unsupported_reason(question) or issue
        if reason or remaining(text):
            return self.state("unsupported", reason) if reason else self.state("keyword")
        try:
            fields = {key: value for key, value in values.items() if key in {"view", "sort", "direction"}}
            if values.get("country"):
                fields["countries"] = [values["country"]]
            if values.get("genre"):
                fields["genres"] = [values["genre"]]
            if values.get("person"):
                fields["people"] = [SearchPerson(name=values["person"], role=values.get("person_role", "any"))]
            if values.get("decade"):
                fields.update(year_min=values["decade"], year_max=values["decade"] + 9)
            return self.executor.query(SearchPlan(version="search-plan.v2", **fields))
        except ValidationError:
            return self.state("unsupported", "invalid_request")

    def summaries(self, ids):
        with Session(self.engine) as session:
            film = LibraryFilmReadModel
            rows = session.exec(select(film.film_id, film.payload).where(film.visible.is_(True),
                film.film_id.in_(ids)))
            return {key: payload for key, payload in rows}

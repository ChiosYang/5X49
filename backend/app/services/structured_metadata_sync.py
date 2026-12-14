from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlmodel import Session, select

from app.services.language_metadata import sync_languages
from app.canonical_models import (
    Concept,
    ConceptAlias,
    Credit,
    CreditProvenance,
    ExternalIdentity,
    Film,
    FilmCountry,
    FilmCountryProvenance,
    FilmTitle,
    PersonAlias,
    GraphEntity,
    Person,
    StructuredMetadataReview,
)
from app.contracts.structured_metadata import (
    PROVISIONAL_PERSON_PROVIDER,
    CreditObservation,
    ObservationIssue,
    StructuredMetadataObservation,
    credit_semantic_key,
    normalize_metadata_text,
    provisional_person_external_id,
    structured_metadata_review_key,
)
from app.services.genre_assertion_sync import (
    ResolvedGenreAssertion,
    genre_assertion_synchronizer,
)
from app.services.provenance_resolver import SOURCE_PRECEDENCE, provenance_resolver
from app.services.structured_metadata_vocab import (
    GENRE_VOCABULARY_VERSION,
    STRUCTURED_METADATA_VOCABULARY,
)


_FIELD_TO_GROUP = {
    "title": "titles",
    "country": "countries",
    "person": "credits",
    "credit": "credits",
    "concept": "genres",
}


@dataclass(frozen=True)
class StructuredMetadataSyncResult:
    titles_active: int
    countries_active: int
    credits_active: int
    genre_assertions_active: int
    reviews_open: int


def _chunks(values: list[str], size: int = 400):
    for offset in range(0, len(values), size):
        yield values[offset:offset + size]


class StructuredMetadataSynchronizer:
    def ensure_genre_vocabulary(self, session: Session) -> None:
        if session.info.get("genre_vocabulary_ensured"):
            return
        concepts_by_key = {
            concept.canonical_key: concept
            for concept in session.exec(select(Concept).where(Concept.kind == "genre")).all()
        }
        missing_defs = [
            definition
            for definition in STRUCTURED_METADATA_VOCABULARY.genres
            if definition.canonical_key not in concepts_by_key
        ]
        if missing_defs:
            new_graphs: list[GraphEntity] = []
            new_concepts: list[Concept] = []
            for definition in missing_defs:
                concept_id = self._new_id("concept")
                new_graphs.append(GraphEntity(id=concept_id, entity_type="concept"))
                concept = Concept(
                    id=concept_id,
                    kind="genre",
                    canonical_key=definition.canonical_key,
                    canonical_name=definition.canonical_name,
                    lifecycle_status="active",
                )
                new_concepts.append(concept)
                concepts_by_key[definition.canonical_key] = concept
            session.add_all(new_graphs)
            session.flush()
            session.add_all(new_concepts)
            session.flush()

        concept_ids = [
            concepts_by_key[definition.canonical_key].id
            for definition in STRUCTURED_METADATA_VOCABULARY.genres
        ]
        existing_aliases: set[tuple[str, str, str]] = set()
        for chunk in _chunks(concept_ids):
            existing_aliases.update(
                session.exec(
                    select(
                        ConceptAlias.concept_id,
                        ConceptAlias.locale,
                        ConceptAlias.normalized_alias,
                    ).where(ConceptAlias.concept_id.in_(chunk))
                ).all()
            )
        new_aliases: list[ConceptAlias] = []
        for definition in STRUCTURED_METADATA_VOCABULARY.genres:
            concept = concepts_by_key.get(definition.canonical_key)
            if concept is None:
                raise RuntimeError("genre concept could not be created")
            for locale, alias in definition.aliases:
                normalized_alias = normalize_metadata_text(alias)
                key = (concept.id, locale, normalized_alias)
                if key not in existing_aliases:
                    existing_aliases.add(key)
                    new_aliases.append(
                        ConceptAlias(
                            id=self._new_id("concept_alias"),
                            concept_id=concept.id,
                            locale=locale,
                            alias=alias,
                            normalized_alias=normalized_alias,
                            provenance_ref=GENRE_VOCABULARY_VERSION,
                        )
                    )
        if new_aliases:
            session.add_all(new_aliases)
            session.flush()
        session.info["genre_vocabulary_ensured"] = True

    def sync(
        self,
        session: Session,
        *,
        film_id: str,
        library_item_id: str | None,
        observation: StructuredMetadataObservation,
        materialize_genre_assertions: bool = True,
    ) -> StructuredMetadataSyncResult:
        if session.get(Film, film_id) is None:
            raise ValueError("structured metadata Film does not exist")
        self.ensure_genre_vocabulary(session)
        sync_languages(session, film_id, observation)
        current_review_keys: set[str] = set()

        if "titles" in observation.complete_fields:
            self._sync_titles(session, film_id, observation)
        if "countries" in observation.complete_fields:
            self._sync_countries(
                session,
                film_id,
                library_item_id,
                observation,
                current_review_keys,
            )
        if "credits" in observation.complete_fields:
            self._sync_credits(
                session,
                film_id,
                library_item_id,
                observation,
                current_review_keys,
            )
        genre_assertions_active = 0
        if "genres" in observation.complete_fields:
            genre_assertions_active = self._sync_genres(
                session,
                film_id,
                library_item_id,
                observation,
                current_review_keys,
                materialize_genre_assertions=materialize_genre_assertions,
            )
        for issue in observation.issues:
            current_review_keys.add(
                self._upsert_review(
                    session,
                    film_id=film_id,
                    library_item_id=library_item_id,
                    observation=observation,
                    issue=issue,
                )
            )

        self._resolve_obsolete_reviews(
            session,
            film_id=film_id,
            observation=observation,
            current_review_keys=current_review_keys,
        )
        resolved = provenance_resolver.materialize_film(session, film_id)
        session.flush()
        return StructuredMetadataSyncResult(
            titles_active=self._active_title_count(session, film_id),
            countries_active=len(resolved.countries.value),
            credits_active=len(resolved.credits.value),
            genre_assertions_active=genre_assertions_active,
            reviews_open=len(
                session.exec(
                    select(StructuredMetadataReview)
                    .where(StructuredMetadataReview.film_id == film_id)
                    .where(StructuredMetadataReview.status == "open")
                ).all()
            ),
        )

    def selected_country_codes(self, session: Session, film_id: str) -> tuple[str, ...]:
        return provenance_resolver.resolve_countries(session, film_id).value

    def selected_credit_ids(self, session: Session, film_id: str) -> tuple[str, ...]:
        return provenance_resolver.resolve_credits(session, film_id).value

    @staticmethod
    def source_rank(origin_kind: str) -> int:
        return provenance_resolver.source_rank(origin_kind)

    def _sync_titles(
        self,
        session: Session,
        film_id: str,
        observation: StructuredMetadataObservation,
    ) -> None:
        desired: set[tuple[str, str, str]] = set()
        for item in observation.titles:
            title = item.title.strip()
            normalized = normalize_metadata_text(title)
            key = (item.locale, item.title_type, normalized)
            if key in desired:
                continue
            desired.add(key)
            existing = session.exec(
                select(FilmTitle)
                .where(FilmTitle.film_id == film_id)
                .where(FilmTitle.locale == item.locale)
                .where(FilmTitle.title_type == item.title_type)
                .where(FilmTitle.normalized_title == normalized)
                .where(FilmTitle.origin_kind == observation.origin_kind)
                .where(FilmTitle.origin_ref == observation.origin_ref)
            ).first()
            if existing is None:
                session.add(
                    FilmTitle(
                        id=self._new_id("title"),
                        film_id=film_id,
                        locale=item.locale,
                        title_type=item.title_type,
                        title=title,
                        normalized_title=normalized,
                        origin_kind=observation.origin_kind,
                        origin_ref=observation.origin_ref,
                        observed_at=observation.observed_at,
                    )
                )
            elif existing.superseded_at is not None:
                existing.superseded_at = None
                existing.observed_at = observation.observed_at
                existing.title = title
                session.add(existing)

        now = self._now()
        existing_titles = session.exec(
            select(FilmTitle)
            .where(FilmTitle.film_id == film_id)
            .where(FilmTitle.origin_kind == observation.origin_kind)
            .where(FilmTitle.origin_ref == observation.origin_ref)
            .where(FilmTitle.superseded_at.is_(None))
        ).all()
        for existing in existing_titles:
            key = (existing.locale, existing.title_type, existing.normalized_title)
            # Canonical/original retain their existing current-source selection.
            # A localized response cannot retract another language's reliable
            # localized/alternative search names. An und/NFO snapshot is complete.
            # TMDB alternatives are not localized response titles. Only a
            # complete alternative-title payload owns their withdrawal.
            if (observation.origin_kind == "tmdb" and existing.title_type == "alternative"
                    and existing.locale == "und"):
                if getattr(observation, "alternative_titles_complete", False) and key not in desired:
                    existing.superseded_at = now
                    session.add(existing)
                continue
            if (observation.locale != "und" and existing.title_type in {"localized", "alternative"}
                    and existing.locale.casefold() != observation.locale.casefold()):
                continue
            if key not in desired:
                existing.superseded_at = now
                session.add(existing)

    def _sync_countries(
        self,
        session: Session,
        film_id: str,
        library_item_id: str | None,
        observation: StructuredMetadataObservation,
        current_review_keys: set[str],
    ) -> None:
        desired_codes: set[str] = set()
        for item in observation.countries:
            code = STRUCTURED_METADATA_VOCABULARY.resolve_country(item.value)
            if code is None:
                current_review_keys.add(
                    self._upsert_review(
                        session,
                        film_id=film_id,
                        library_item_id=library_item_id,
                        observation=observation,
                        issue=ObservationIssue("country", "country_unmapped", item.value),
                    )
                )
                continue
            desired_codes.add(code)
            country = session.exec(
                select(FilmCountry)
                .where(FilmCountry.film_id == film_id)
                .where(FilmCountry.iso_3166_1 == code)
            ).first()
            if country is None:
                country = FilmCountry(
                    id=self._new_id("country"),
                    film_id=film_id,
                    iso_3166_1=code,
                )
                session.add(country)
                session.flush()
            provenance = session.exec(
                select(FilmCountryProvenance)
                .where(FilmCountryProvenance.film_country_id == country.id)
                .where(FilmCountryProvenance.origin_kind == observation.origin_kind)
                .where(FilmCountryProvenance.origin_ref == observation.origin_ref)
            ).first()
            if provenance is None:
                session.add(
                    FilmCountryProvenance(
                        id=self._new_id("country_provenance"),
                        film_country_id=country.id,
                        origin_kind=observation.origin_kind,
                        origin_ref=observation.origin_ref,
                        observed_at=observation.observed_at,
                    )
                )
            elif provenance.superseded_at is not None:
                provenance.superseded_at = None
                provenance.observed_at = observation.observed_at
                session.add(provenance)

        now = self._now()
        provenance_rows = session.exec(
            select(FilmCountryProvenance)
            .where(FilmCountryProvenance.origin_kind == observation.origin_kind)
            .where(FilmCountryProvenance.origin_ref == observation.origin_ref)
            .where(FilmCountryProvenance.superseded_at.is_(None))
        ).all()
        for provenance in provenance_rows:
            country = session.get(FilmCountry, provenance.film_country_id)
            if country is not None and country.film_id == film_id and country.iso_3166_1 not in desired_codes:
                provenance.superseded_at = now
                session.add(provenance)

    def _sync_credits(
        self,
        session: Session,
        film_id: str,
        library_item_id: str | None,
        observation: StructuredMetadataObservation,
        current_review_keys: set[str],
    ) -> None:
        desired_keys: set[str] = set()
        desired_aliases: set[tuple[str, str, str]] = set()
        observed_people: set[str] = set()
        alias_locale = observation.locale.casefold()

        # 1. Batch-prefetch ExternalIdentity, GraphEntity, Person, and active identity owners.
        ext_ids_by_provider: dict[str, set[str]] = {}
        credit_keys: list[tuple[CreditObservation, str, str]] = []
        for item in observation.credits:
            provider = item.provider or PROVISIONAL_PERSON_PROVIDER
            external_id = item.external_id or provisional_person_external_id(
                observation.source_instance_id,
                item.name,
            )
            ext_ids_by_provider.setdefault(provider, set()).add(external_id)
            credit_keys.append((item, provider, external_id))

        identities_by_key: dict[tuple[str, str], ExternalIdentity] = {}
        for provider, ext_ids in ext_ids_by_provider.items():
            for chunk in _chunks(sorted(ext_ids)):
                for identity in session.exec(
                    select(ExternalIdentity)
                    .where(ExternalIdentity.provider == provider)
                    .where(ExternalIdentity.external_id.in_(chunk))
                ).all():
                    identities_by_key[(identity.provider, identity.external_id)] = identity

        matched_entity_ids = sorted({identity.entity_id for identity in identities_by_key.values()})
        graphs_by_id: dict[str, GraphEntity] = {}
        people_by_id: dict[str, Person] = {}
        active_identities_by_entity: dict[str, list[ExternalIdentity]] = {}
        for chunk in _chunks(matched_entity_ids):
            for graph in session.exec(select(GraphEntity).where(GraphEntity.id.in_(chunk))).all():
                graphs_by_id[graph.id] = graph
            for person in session.exec(select(Person).where(Person.id.in_(chunk))).all():
                people_by_id[person.id] = person
            for owner in session.exec(
                select(ExternalIdentity).where(
                    ExternalIdentity.entity_id.in_(chunk),
                    ExternalIdentity.identity_status == "active",
                )
            ).all():
                active_identities_by_entity.setdefault(owner.entity_id, []).append(owner)

        # 2. Resolve or stage all people for this film in memory, then flush in two bulk steps.
        resolved_entries: list[tuple[CreditObservation, Person, ExternalIdentity | None]] = []
        new_graphs: list[GraphEntity] = []
        new_people: list[Person] = []
        new_identities: list[ExternalIdentity] = []
        staged_new_person_ids: set[str] = set()
        obs_rank = self.source_rank(observation.origin_kind)
        for item, provider, external_id in credit_keys:
            key = (provider, external_id)
            identity = identities_by_key.get(key)
            if identity is not None:
                graph = graphs_by_id.get(identity.entity_id)
                person = people_by_id.get(identity.entity_id)
                if graph is None or graph.entity_type != "person" or person is None:
                    current_review_keys.add(
                        self._upsert_review(
                            session,
                            film_id=film_id,
                            library_item_id=library_item_id,
                            observation=observation,
                            issue=ObservationIssue(
                                "person",
                                "person_identity_conflict",
                                {"provider": provider, "external_id": external_id},
                            ),
                        )
                    )
                    continue
                owners = active_identities_by_entity.get(person.id, [])
                name_rank = min(
                    (self.source_rank(x.provenance_kind) for x in owners),
                    default=self.source_rank(identity.provenance_kind),
                )
                if obs_rank <= name_rank:
                    stripped = item.name.strip()
                    normalized_name = normalize_metadata_text(item.name)
                    if person.canonical_name != stripped or person.normalized_name != normalized_name:
                        person.canonical_name = stripped
                        person.normalized_name = normalized_name
                        person.updated_at = observation.observed_at
                        identity.provenance_kind = observation.origin_kind
                        identity.provenance_ref = observation.origin_ref
                        identity.updated_at = observation.observed_at
                        if person.id not in staged_new_person_ids:
                            session.add(person)
                            session.add(identity)
                active_match = None
                if item.provider and item.external_id:
                    for owner in owners:
                        if owner.provider == item.provider and owner.external_id == item.external_id:
                            active_match = owner
                            break
                resolved_entries.append((item, person, active_match))
            else:
                person_id = self._new_id("person")
                now_obs = observation.observed_at
                graph = GraphEntity(id=person_id, entity_type="person", created_at=now_obs, updated_at=now_obs)
                person = Person(
                    id=person_id,
                    canonical_name=item.name.strip(),
                    normalized_name=normalize_metadata_text(item.name),
                    resolution_status="verified" if item.provider and item.external_id else "provisional",
                    lifecycle_status="active",
                    created_at=now_obs,
                    updated_at=now_obs,
                )
                identity = ExternalIdentity(
                    id=self._new_id("identity"),
                    entity_id=person_id,
                    provider=provider,
                    external_id=external_id,
                    identity_status="active",
                    verified_at=now_obs if item.provider and item.external_id else None,
                    provenance_kind=observation.origin_kind,
                    provenance_ref=observation.origin_ref,
                    created_at=now_obs,
                    updated_at=now_obs,
                )
                new_graphs.append(graph)
                new_people.append(person)
                new_identities.append(identity)
                staged_new_person_ids.add(person_id)
                graphs_by_id[person_id] = graph
                people_by_id[person_id] = person
                identities_by_key[key] = identity
                active_identities_by_entity.setdefault(person_id, []).append(identity)
                active_match = identity if (item.provider and item.external_id) else None
                resolved_entries.append((item, person, active_match))

        if new_graphs:
            session.add_all(new_graphs)
            session.flush()
            session.add_all(new_people)
            session.add_all(new_identities)
            session.flush()

        # 3. Batch-prefetch existing PersonAlias, Credit, and CreditProvenance rows for this film.
        existing_aliases_by_key: dict[tuple[str, str, str], PersonAlias] = {}
        for existing_alias in session.exec(
            select(PersonAlias).where(
                PersonAlias.film_id == film_id,
                PersonAlias.origin_kind == observation.origin_kind,
                PersonAlias.origin_ref == observation.origin_ref,
            )
        ).all():
            existing_aliases_by_key[
                (existing_alias.person_id, existing_alias.normalized_name, existing_alias.locale)
            ] = existing_alias

        semantic_keys_list = [
            credit_semantic_key(film_id, person.id, item.department, item.job, item.character)
            for item, person, _identity in resolved_entries
        ]
        credits_by_key: dict[str, Credit] = {}
        for chunk in _chunks(sorted(set(semantic_keys_list))):
            for credit in session.exec(select(Credit).where(Credit.semantic_key.in_(chunk))).all():
                credits_by_key[credit.semantic_key] = credit

        matched_credit_ids = [credit.id for credit in credits_by_key.values()]
        provenances_by_credit: dict[str, list[CreditProvenance]] = {}
        for chunk in _chunks(matched_credit_ids):
            for prov in session.exec(
                select(CreditProvenance).where(CreditProvenance.credit_id.in_(chunk))
            ).all():
                provenances_by_credit.setdefault(prov.credit_id, []).append(prov)

        # 4. Stage PersonAliases and Credits, flush new Credits once, then upsert CreditProvenances.
        new_aliases: list[PersonAlias] = []
        new_credits: list[Credit] = []
        credit_order_refs: list[Credit] = []
        for (item, person, identity), semantic_key in zip(resolved_entries, semantic_keys_list, strict=True):
            observed_people.add(person.id)
            if identity is not None:
                for name, locale in ((item.name, "und"), *((alias_name, alias_locale) for alias_name in item.aliases)):
                    normalized = normalize_metadata_text(name)
                    alias_key = (person.id, normalized, locale)
                    desired_aliases.add(alias_key)
                    alias = existing_aliases_by_key.get(alias_key)
                    stripped_name = name.strip()
                    if alias is None:
                        alias = PersonAlias(
                            id=self._new_id("person_alias"),
                            person_id=person.id,
                            film_id=film_id,
                            identity_id=identity.id,
                            locale=locale,
                            name=stripped_name,
                            normalized_name=normalized,
                            origin_kind=observation.origin_kind,
                            origin_ref=observation.origin_ref,
                            observed_at=observation.observed_at,
                        )
                        existing_aliases_by_key[alias_key] = alias
                        new_aliases.append(alias)
                    elif (
                        alias.superseded_at is not None
                        or alias.identity_id != identity.id
                        or alias.name != stripped_name
                    ):
                        alias.superseded_at = None
                        alias.identity_id = identity.id
                        alias.name = stripped_name
                        alias.observed_at = observation.observed_at
                        session.add(alias)
            desired_keys.add(semantic_key)
            credit = credits_by_key.get(semantic_key)
            if credit is None:
                credit = Credit(
                    id=self._new_id("credit"),
                    film_id=film_id,
                    person_id=person.id,
                    department=item.department.strip(),
                    job=item.job.strip(),
                    character=item.character.strip(),
                    billing_order=item.billing_order,
                    semantic_key=semantic_key,
                )
                credits_by_key[semantic_key] = credit
                new_credits.append(credit)
            else:
                active_provs = [
                    prov for prov in provenances_by_credit.get(credit.id, ())
                    if prov.superseded_at is None
                ]
                owns_order = not active_provs or obs_rank <= min(
                    self.source_rank(prov.origin_kind) for prov in active_provs
                )
                if owns_order and credit.billing_order != item.billing_order:
                    credit.billing_order = item.billing_order
                    credit.updated_at = observation.observed_at
                    session.add(credit)
            credit_order_refs.append(credit)

        if new_aliases:
            session.add_all(new_aliases)
        if new_credits:
            session.add_all(new_credits)
            session.flush()

        new_provenances: list[CreditProvenance] = []
        for credit in credit_order_refs:
            existing_for_credit = provenances_by_credit.setdefault(credit.id, [])
            provenance = next(
                (
                    prov for prov in existing_for_credit
                    if prov.origin_kind == observation.origin_kind
                    and prov.origin_ref == observation.origin_ref
                ),
                None,
            )
            if provenance is None:
                provenance = CreditProvenance(
                    id=self._new_id("credit_provenance"),
                    credit_id=credit.id,
                    origin_kind=observation.origin_kind,
                    origin_ref=observation.origin_ref,
                    observed_at=observation.observed_at,
                )
                existing_for_credit.append(provenance)
                new_provenances.append(provenance)
            elif provenance.superseded_at is not None:
                provenance.superseded_at = None
                provenance.observed_at = observation.observed_at
                session.add(provenance)
        if new_provenances:
            session.add_all(new_provenances)

        now = self._now()
        complete_roles=getattr(observation,"complete_credit_roles",None)
        def has_untouched_role(person_id):
            if complete_roles is None:return False
            pairs=session.exec(select(Credit.department,Credit.job).join(CreditProvenance,
                CreditProvenance.credit_id==Credit.id).where(Credit.person_id==person_id,
                Credit.film_id==film_id,CreditProvenance.origin_kind==observation.origin_kind,
                CreditProvenance.origin_ref==observation.origin_ref,CreditProvenance.superseded_at.is_(None))).all()
            return any(tuple(pair) not in complete_roles for pair in pairs)
        for alias in existing_aliases_by_key.values():
            if alias.superseded_at is not None:
                continue
            # A language refresh retracts only its own literal names. Removing
            # or changing the credited identity retracts every language from
            # this source, so old names cannot migrate to a different person.
            if has_untouched_role(alias.person_id):continue
            if (alias.person_id not in observed_people or alias.locale in {"und", alias_locale}
                    and (alias.person_id, alias.normalized_name, alias.locale) not in desired_aliases):
                alias.superseded_at = now
                session.add(alias)
        provenance_rows = session.exec(
            select(CreditProvenance)
            .where(CreditProvenance.origin_kind == observation.origin_kind)
            .where(CreditProvenance.origin_ref == observation.origin_ref)
            .where(CreditProvenance.superseded_at.is_(None))
        ).all()
        credits_by_id = {credit.id: credit for credit in credits_by_key.values()}
        missing_credit_ids = sorted({
            prov.credit_id for prov in provenance_rows if prov.credit_id not in credits_by_id
        })
        for chunk in _chunks(missing_credit_ids):
            for credit in session.exec(select(Credit).where(Credit.id.in_(chunk))).all():
                credits_by_id[credit.id] = credit
        for provenance in provenance_rows:
            credit = credits_by_id.get(provenance.credit_id)
            if credit is not None and complete_roles is not None and (credit.department,credit.job) not in complete_roles:continue
            if credit is not None and credit.film_id == film_id and credit.semantic_key not in desired_keys:
                provenance.superseded_at = now
                session.add(provenance)

    def _sync_genres(
        self,
        session: Session,
        film_id: str,
        library_item_id: str | None,
        observation: StructuredMetadataObservation,
        current_review_keys: set[str],
        *,
        materialize_genre_assertions: bool,
    ) -> int:
        resolved_assertions: list[ResolvedGenreAssertion] = []
        for item in observation.genres:
            resolved = STRUCTURED_METADATA_VOCABULARY.resolve_genre(
                item.tmdb_id if item.tmdb_id is not None else item.value
            )
            if resolved is None:
                raw_value: Any = (
                    {"provider": "tmdb", "id": item.tmdb_id, "value": item.value}
                    if item.tmdb_id is not None
                    else item.value
                )
                current_review_keys.add(
                    self._upsert_review(
                        session,
                        film_id=film_id,
                        library_item_id=library_item_id,
                        observation=observation,
                        issue=ObservationIssue("concept", "genre_unmapped", raw_value),
                    )
                )
                continue

            concept = session.exec(
                select(Concept)
                .where(Concept.kind == "genre")
                .where(Concept.canonical_key == resolved.canonical_key)
            ).first()
            graph = session.get(GraphEntity, concept.id) if concept is not None else None
            if (
                concept is None
                or graph is None
                or graph.entity_type != "concept"
                or graph.lifecycle_status != "active"
                or concept.lifecycle_status != "active"
            ):
                current_review_keys.add(
                    self._upsert_review(
                        session,
                        film_id=film_id,
                        library_item_id=library_item_id,
                        observation=observation,
                        issue=ObservationIssue(
                            "concept",
                            "genre_concept_conflict",
                            {"canonical_key": resolved.canonical_key},
                        ),
                    )
                )
                continue

            if not genre_assertion_synchronizer.supports_origin(observation.origin_kind):
                current_review_keys.add(
                    self._upsert_review(
                        session,
                        film_id=film_id,
                        library_item_id=library_item_id,
                        observation=observation,
                        issue=ObservationIssue(
                            "concept",
                            "genre_assertion_requires_user_review",
                            {
                                "canonical_key": resolved.canonical_key,
                                "origin_kind": observation.origin_kind,
                            },
                        ),
                    )
                )
                continue

            resolved_assertions.append(
                ResolvedGenreAssertion(
                    concept_id=concept.id,
                    canonical_key=resolved.canonical_key,
                    observed_value=item.value,
                    provider_id=item.tmdb_id,
                )
            )

        if not materialize_genre_assertions:
            return 0
        if not genre_assertion_synchronizer.supports_origin(observation.origin_kind):
            return genre_assertion_synchronizer.active_count(session, film_id)
        return genre_assertion_synchronizer.sync(
            session,
            film_id=film_id,
            origin_kind=observation.origin_kind,
            origin_ref=observation.origin_ref,
            observed_at=observation.observed_at,
            genres=tuple(resolved_assertions),
        ).active_assertions

    def _resolve_person(
        self,
        session: Session,
        *,
        film_id: str,
        library_item_id: str | None,
        observation: StructuredMetadataObservation,
        credit: CreditObservation,
        current_review_keys: set[str],
    ) -> Person | None:
        provider = credit.provider or PROVISIONAL_PERSON_PROVIDER
        external_id = credit.external_id or provisional_person_external_id(
            observation.source_instance_id,
            credit.name,
        )
        identity = session.exec(
            select(ExternalIdentity)
            .where(ExternalIdentity.provider == provider)
            .where(ExternalIdentity.external_id == external_id)
        ).first()
        if identity is not None:
            graph = session.get(GraphEntity, identity.entity_id)
            person = session.get(Person, identity.entity_id)
            if graph is None or graph.entity_type != "person" or person is None:
                current_review_keys.add(
                    self._upsert_review(
                        session,
                        film_id=film_id,
                        library_item_id=library_item_id,
                        observation=observation,
                        issue=ObservationIssue(
                            "person",
                            "person_identity_conflict",
                            {"provider": provider, "external_id": external_id},
                        ),
                    )
                )
                return None
            # Adding a verified provider ID must not silently replace an existing
            # NFO/curated canonical name. Public aliases carry alternate spelling.
            owners=session.exec(select(ExternalIdentity).where(ExternalIdentity.entity_id==person.id,
                ExternalIdentity.identity_status=="active")).all()
            name_rank=min((self.source_rank(x.provenance_kind) for x in owners),default=self.source_rank(identity.provenance_kind))
            if self.source_rank(observation.origin_kind) <= name_rank:
                normalized_name = normalize_metadata_text(credit.name)
                if person.canonical_name != credit.name.strip() or person.normalized_name != normalized_name:
                    person.canonical_name = credit.name.strip()
                    person.normalized_name = normalized_name
                    person.updated_at = observation.observed_at
                    session.add(person)
                    identity.provenance_kind = observation.origin_kind
                    identity.provenance_ref = observation.origin_ref
                    identity.updated_at = observation.observed_at
                    session.add(identity)
            return person

        person_id = self._new_id("person")
        now = observation.observed_at
        session.add(GraphEntity(id=person_id, entity_type="person", created_at=now, updated_at=now))
        session.flush()
        session.add(
            Person(
                id=person_id,
                canonical_name=credit.name.strip(),
                normalized_name=normalize_metadata_text(credit.name),
                resolution_status="verified" if credit.provider and credit.external_id else "provisional",
                lifecycle_status="active",
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            ExternalIdentity(
                id=self._new_id("identity"),
                entity_id=person_id,
                provider=provider,
                external_id=external_id,
                identity_status="active",
                verified_at=now if credit.provider and credit.external_id else None,
                provenance_kind=observation.origin_kind,
                provenance_ref=observation.origin_ref,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        return session.get(Person, person_id)

    def _upsert_review(
        self,
        session: Session,
        *,
        film_id: str,
        library_item_id: str | None,
        observation: StructuredMetadataObservation,
        issue: ObservationIssue,
    ) -> str:
        review_key, raw_hash = structured_metadata_review_key(
            film_id=film_id,
            field_kind=issue.field_kind,
            reason_code=issue.reason_code,
            origin_kind=observation.origin_kind,
            origin_ref=observation.origin_ref,
            raw_value=issue.raw_value,
        )
        existing = session.exec(
            select(StructuredMetadataReview).where(
                StructuredMetadataReview.review_key == review_key
            )
        ).first()
        if existing is None:
            session.add(
                StructuredMetadataReview(
                    id=self._new_id("metadata_review"),
                    film_id=film_id,
                    library_item_id=library_item_id,
                    field_kind=issue.field_kind,
                    reason_code=issue.reason_code,
                    raw_value=issue.raw_value,
                    raw_value_hash=raw_hash,
                    origin_kind=observation.origin_kind,
                    origin_ref=observation.origin_ref,
                    review_key=review_key,
                    status="open",
                )
            )
        elif existing.status == "resolved":
            existing.status = "open"
            existing.resolved_at = None
            existing.updated_at = observation.observed_at
            session.add(existing)
        return review_key

    def _resolve_obsolete_reviews(
        self,
        session: Session,
        *,
        film_id: str,
        observation: StructuredMetadataObservation,
        current_review_keys: set[str],
    ) -> None:
        now = self._now()
        reviews = session.exec(
            select(StructuredMetadataReview)
            .where(StructuredMetadataReview.film_id == film_id)
            .where(StructuredMetadataReview.origin_kind == observation.origin_kind)
            .where(StructuredMetadataReview.origin_ref == observation.origin_ref)
            .where(StructuredMetadataReview.status == "open")
        ).all()
        for review in reviews:
            group = _FIELD_TO_GROUP[review.field_kind]
            if group in observation.complete_fields and review.review_key not in current_review_keys:
                review.status = "resolved"
                review.resolved_at = now
                review.updated_at = now
                session.add(review)

    def _materialize_selected_titles(self, session: Session, film_id: str) -> None:
        provenance_resolver.materialize_film(session, film_id)

    def _observation_owns_credit_order(
        self,
        session: Session,
        credit: Credit,
        origin_kind: str,
    ) -> bool:
        active = session.exec(
            select(CreditProvenance)
            .where(CreditProvenance.credit_id == credit.id)
            .where(CreditProvenance.superseded_at.is_(None))
        ).all()
        if not active:
            return True
        best = min(self.source_rank(item.origin_kind) for item in active)
        return self.source_rank(origin_kind) <= best

    @staticmethod
    def _active_title_count(session: Session, film_id: str) -> int:
        return len(
            session.exec(
                select(FilmTitle)
                .where(FilmTitle.film_id == film_id)
                .where(FilmTitle.superseded_at.is_(None))
            ).all()
        )

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}_{uuid4().hex}"

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()


structured_metadata_synchronizer = StructuredMetadataSynchronizer()


__all__ = [
    "SOURCE_PRECEDENCE",
    "StructuredMetadataSyncResult",
    "StructuredMetadataSynchronizer",
    "structured_metadata_synchronizer",
]

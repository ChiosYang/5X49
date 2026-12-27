"""Reuse a completed scan only when both inputs and database output still match.

The bounded receipts live in the scanner process, never in the library or a
backup. A cold start, a changed batch, an ambiguous source or a stale projection
uses the normal resolver. All checks and writes run under BEGIN IMMEDIATE.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass, replace
from threading import Lock

from sqlalchemy import bindparam, or_, select
from sqlmodel import Session

from app.contracts.structured_metadata import (
    PROVISIONAL_PERSON_PROVIDER, StructuredMetadataObservationDraft, normalize_metadata_text,
    provisional_person_external_id,
)
from app.metadata_source_models import FilmMetadataSourceSnapshot
from app.models import (
    AnalysisRun, Assertion, AssertionEvidence, AssertionProvenance, Concept, ConceptAlias, Credit, CreditProvenance,
    ExternalIdentity, Film, FilmCountry, FilmCountryProvenance, FilmExternalScore, FilmMetadataOverride,
    FilmProfileState, FilmTitle, GraphEntity, IdentityReview, LibraryItem,
    LibraryItemLocatorHistory, LocalProfile, MediaAsset, Person, PersonAlias, StructuredMetadataReview,
    Viewing, utc_now_iso,
)
from app.services.canonical_runtime import RuntimeLibraryResolution, canonical_runtime_writer
from app.services.file_identity import FileIdentityObservation
from app.services.projections import projection_coordinator


@dataclass(frozen=True)
class ScanReceipt:
    resolutions: tuple[RuntimeLibraryResolution, ...]
    files: tuple[FileIdentityObservation, ...]
    source_digest: bytes
    timestamped_digest: bytes


class ScanRefresh:
    def __init__(self):
        self._lock = Lock()
        self._receipts: OrderedDict[tuple[bytes, ...], ScanReceipt] = OrderedDict()
        self._engine = None

    @staticmethod
    def _item_key(item, draft) -> bytes | None:
        if (not isinstance(draft, StructuredMetadataObservationDraft) or draft.issues
                or draft.origin_kind not in ("nfo", "filename") or draft.source_instance_id != "local"
                or not item.get("media_path") or item.get("video_parts")
                or item.get("library_status") != "available"
                or draft.observed_at != item.get("metadata_updated_at")
                or draft.observed_at != item.get("last_seen_at")):
            return None
        fields = sorted((k, v) for k, v in item.items() if k not in ("last_seen_at", "metadata_updated_at"))
        return hashlib.sha256(repr((fields, replace(draft, observed_at="scan"))).encode()).digest()

    def key(self, observations, metadata) -> tuple[bytes, ...] | None:
        if not observations or len(observations) > 100:
            return None
        keys = tuple(self._item_key(*pair) for pair in zip(observations, metadata, strict=True))
        return None if None in keys else keys

    @staticmethod
    def _stable_credits(metadata, identities) -> bool:
        # A verified person can also have a provisional ID. Match on the actual
        # person, as the resolver does, so repeated name, provenance or billing
        # changes within a batch still run in their original order.
        people = {(row.provider, row.external_id): row.entity_id for row in identities}
        names = {}
        for draft in metadata:
            roles = set()
            for credit in draft.credits:
                key = (credit.provider or PROVISIONAL_PERSON_PROVIDER,
                       credit.external_id or provisional_person_external_id(draft.source_instance_id, credit.name))
                person = people.get(key)
                name = (key, credit.name.strip())
                role = (person, normalize_metadata_text(credit.department), normalize_metadata_text(credit.job),
                        normalize_metadata_text(credit.character))
                if person is None or role in roles or names.setdefault(person, name) != name:
                    return False
                roles.add(role)
        return True

    def batches(self, engine, observed, size):
        # Preserve scan order while keeping known full batches aligned after
        # an insertion or deletion. A partial batch never grows past size.
        with self._lock:
            known = {key[0]: key for key in self._receipts if len(key) == size} if self._engine is engine else {}
        start = 0
        keys = [self._item_key(o.film, o.structured_metadata) for o in observed] if known else []
        for index in range(1, len(observed)):
            if index - start == size or (keys and keys[index] in known
                    and tuple(keys[index:index + size]) == known[keys[index]]):
                yield observed[start:index]
                start = index
        if observed:
            yield observed[start:]

    def lookup(self, engine, key: tuple[bytes, ...]) -> ScanReceipt | None:
        with self._lock:
            if self._engine is engine:
                return self._receipts.get(key)
            return None

    def remember(self, engine, key: tuple[bytes, ...], receipt: ScanReceipt) -> None:
        with self._lock:
            if self._engine is not engine:
                self._engine = engine
                self._receipts.clear()
            self._receipts[key] = receipt
            self._receipts.move_to_end(key)
            if len(self._receipts) > 256:
                self._receipts.popitem(last=False)

    @staticmethod
    def snapshot(session: Session, observations, metadata, resolutions, files, *,
                 touched: ScanReceipt | None = None) -> ScanReceipt | None:
        films = {r.film_id: r.library_item_id for r in resolutions}
        if (len(films) != len(observations) or None in files
                or not projection_coordinator.tables_available(session)):
            return None
        connection = session.connection()
        source_digest = hashlib.sha256()
        timestamped_digest = hashlib.sha256()

        def rows(model, condition, *, timestamped=False, shared=False):
            # After touch, only the timestamped tables were written. The same
            # transaction still holds the writer lock over all other inputs.
            if touched and not timestamped:
                return ()
            # Core rows avoid creating a second identity map for the batch.
            table = model.__table__
            fields = [c for c in table.c if c.name != "projected_at"] if shared else [table]
            data = connection.execute(select(*fields).where(condition).order_by(*table.primary_key)).all()
            digest = timestamped_digest if timestamped else source_digest
            digest.update(table.name.encode())
            for row in data:
                digest.update(repr(tuple(row)).encode())
            return data

        def related(model, column, ids):
            # A single batch can contain thousands of cast members.
            ids = sorted(ids)
            result = []
            for start in range(0, len(ids), 400):
                result.extend(rows(model, column.in_(ids[start:start + 400])))
            return result

        items = rows(LibraryItem, LibraryItem.film_id.in_(films), timestamped=True)
        sources = {r.library_item_id: canonical_runtime_writer.source_item_key(item)
                   for r, item in zip(resolutions, observations, strict=True)}
        if len(items) != len(films) or any(
                row.id != films[row.film_id] or row.source_instance_id != "local"
                or row.source_item_key != sources[row.id] or row.availability_status != "available"
                or row.resolution_status == "review_required" or row.last_seen_at != row.metadata_updated_at
                for row in items):
            return None
        if (rows(FilmMetadataOverride, FilmMetadataOverride.film_id.in_(films))
                or rows(IdentityReview, or_(IdentityReview.library_item_id.in_(sources),
                                            IdentityReview.film_id.in_(films)))
                or rows(StructuredMetadataReview, StructuredMetadataReview.film_id.in_(films))):
            return None
        seen = {item.id: item.last_seen_at for item in items}
        assets = rows(MediaAsset, or_(MediaAsset.library_item_id.in_(sources), MediaAsset.film_id.in_(films)),
                      timestamped=True)
        expected = {(r.library_item_id if owner == "library" else r.film_id, kind, str(locator))
                    for r, item in zip(resolutions, observations, strict=True)
                    for owner, kind, locator in canonical_runtime_writer.asset_locators(item) if locator}
        active = [a for a in assets if a.availability_status != "retired"]
        if expected != {(a.library_item_id or a.film_id, a.asset_kind, a.locator) for a in active}:
            return None
        # Only source-owned, automatically accepted genres may advance with the
        # scan clock. Other evidence and user decisions need the full resolver.
        assertions = rows(Assertion, Assertion.subject_entity_id.in_(films), timestamped=True)
        owners = {row.id: films[row.subject_entity_id] for row in assertions}
        if len(owners) > 400 or any(
                row.predicate != "HAS_GENRE" or row.review_method != "import_policy"
                or row.review_status != "accepted" or row.superseded_at
                or row.last_seen_at != seen[owners[row.id]] for row in assertions):
            return None
        provenance = rows(AssertionProvenance, AssertionProvenance.assertion_id.in_(owners), timestamped=True)
        if (len(provenance) != len(owners) or {row.assertion_id for row in provenance} != owners.keys()
                or any(row.origin_kind != "nfo" or row.origin_ref != owners[row.assertion_id]
                       or row.superseded_at or row.last_observed_at != seen[row.origin_ref] for row in provenance)):
            return None
        rows(AssertionEvidence, AssertionEvidence.assertion_id.in_(owners))

        rows(Film, Film.id.in_(films), timestamped=True)
        rows(LocalProfile, LocalProfile.profile_key == "local")
        rows(LibraryItemLocatorHistory, LibraryItemLocatorHistory.library_item_id.in_(sources))
        for model in (FilmTitle, FilmMetadataSourceSnapshot, FilmExternalScore, FilmProfileState, Viewing, AnalysisRun):
            rows(model, model.film_id.in_(films))
        # Different NFO spellings for a shared person can change the canonical
        # name more than once during the same batch. Preserve resolver order.
        names = {}
        for alias in rows(PersonAlias, PersonAlias.film_id.in_(films)):
            if alias.origin_kind == "nfo" and not alias.superseded_at:
                if names.setdefault(alias.person_id, alias.name) != alias.name:
                    return None
        credits = rows(Credit, Credit.film_id.in_(films))
        countries = rows(FilmCountry, FilmCountry.film_id.in_(films))
        related(CreditProvenance, CreditProvenance.credit_id, (c.id for c in credits))
        related(FilmCountryProvenance, FilmCountryProvenance.film_country_id, (c.id for c in countries))
        people = {c.person_id for c in credits}
        related(Person, Person.id, people)
        # Search includes active aliases learned on other Films as well.
        if people:
            aliases = (select(PersonAlias.person_id, PersonAlias.name)
                       .join(ExternalIdentity, ExternalIdentity.id == PersonAlias.identity_id)
                       .where(PersonAlias.person_id.in_(select(Credit.person_id).where(Credit.film_id.in_(films))),
                              PersonAlias.superseded_at.is_(None), ExternalIdentity.identity_status == "active")
                       .distinct().order_by(PersonAlias.person_id, PersonAlias.name))
            for row in connection.execute(aliases):
                source_digest.update(repr(tuple(row)).encode())
        identities = related(ExternalIdentity, ExternalIdentity.entity_id, people | films.keys())
        if not touched and not ScanRefresh._stable_credits(metadata, identities):
            return None
        # A disputed provider ID may already belong to a Film outside this
        # batch. Its later activation must still trigger identity resolution.
        active_ids = {}
        for row in identities:
            if row.entity_id not in films or row.identity_status != "active":
                continue
            # The first match on one provider can introduce a second ID on
            # another. Let the next identity_target() raise the normal review.
            pair = (row.entity_id, row.provider)
            if active_ids.setdefault(pair, row.external_id) != row.external_id:
                return None
        if not touched and any(
                active_ids.get((r.film_id, provider)) != value
                for r, item in zip(resolutions, observations, strict=True)
                for provider, value in canonical_runtime_writer._identities(item).items()):
            return None
        concepts = {c.id for c in rows(Concept, Concept.kind == "genre")}
        related(ConceptAlias, ConceptAlias.concept_id, concepts)
        related(GraphEntity, GraphEntity.id, people | films.keys() | concepts)
        nodes = people | films.keys() | {row.object_entity_id for row in assertions}
        projection_coordinator.scan_digest(session, films, nodes, rows)
        return ScanReceipt(tuple(resolutions), tuple(files),
                           touched.source_digest if touched else source_digest.digest(), timestamped_digest.digest())

    @staticmethod
    def touch(session: Session, observations, receipt: ScanReceipt) -> bool:
        times = {r.film_id: item["last_seen_at"]
                 for r, item in zip(receipt.resolutions, observations, strict=True)}
        params = [{"fid": r.film_id, "iid": r.library_item_id, "seen": times[r.film_id], "now": utc_now_iso()}
                  for r in receipt.resolutions]
        if not projection_coordinator.refresh_scan_times(session, times):
            return False
        # Core updates bypass the general per-Film rebuild hook. The validated
        # projections above and the canonical timestamps commit atomically.
        fid, iid, stamp, now = map(bindparam, ("fid", "iid", "seen", "now"))
        connection = session.connection()
        for model, where, values in (
            (Film, Film.id == fid, dict(updated_at=now)),
            (LibraryItem, LibraryItem.id == iid, dict(updated_at=now, last_seen_at=stamp, metadata_updated_at=stamp)),
            (MediaAsset, or_(MediaAsset.library_item_id == iid, MediaAsset.film_id == fid)
             & (MediaAsset.availability_status != "retired"), dict(updated_at=now, last_observed_at=stamp)),
            (Assertion, (Assertion.subject_entity_id == fid) & (Assertion.predicate == "HAS_GENRE"),
             dict(updated_at=stamp, last_seen_at=stamp)),
            (AssertionProvenance, (AssertionProvenance.origin_ref == iid) & AssertionProvenance.assertion_id.in_(
                select(Assertion.id).where(Assertion.subject_entity_id == fid, Assertion.predicate == "HAS_GENRE")),
             dict(last_observed_at=stamp)),
        ):
            connection.execute(model.__table__.update().where(where).values(**values), params)
        return True


scan_refresh = ScanRefresh()

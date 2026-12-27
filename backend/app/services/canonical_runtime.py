from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from app.contracts.structured_metadata import (
    StructuredMetadataObservation,
    StructuredMetadataObservationDraft,
    canonical_json_hash,
)
from app.models import (
    ExternalIdentity,
    EventRecord,
    Film,
    FilmMetadataOverride,
    FilmProfileState,
    GraphEntity,
    IdentityReview,
    LibraryItem,
    LibraryItemLocatorHistory,
    LocalProfile,
    MediaAsset,
    Viewing,
    utc_now_iso,
)
from app.services.media_roots import configured_root, explicitly_absent
from app.services.file_identity import FileIdentityObservation, observe_file
from app.services.structured_metadata_sync import structured_metadata_synchronizer


SOURCE_INSTANCE_ID = "local"


@dataclass(frozen=True)
class RuntimeLibraryResolution:
    film_id: str
    library_item_id: str


class AmbiguousRelink(RuntimeError):
    def __init__(self, observation: FileIdentityObservation, library_item_ids: list[str]):
        super().__init__("Multiple library items share the same file fingerprint")
        self.observation = observation
        self.library_item_ids = library_item_ids


class RelinkIdentityConflict(RuntimeError):
    pass


class RelinkCopyConflict(RuntimeError):
    pass


class CanonicalRuntimeWriter:
    """Synchronize canonical library rows inside the caller's transaction."""

    def sync_observation(
        self,
        session: Session,
        observation: dict[str, Any],
        *,
        preserve_id: str | None = None,
        file_observation: FileIdentityObservation | None = None,
        force_library_item_id: str | None = None,
        review_reason: str | None = None,
        review_context: dict[str, Any] | None = None,
        preserve_scrape_state: bool = False,
        structured_metadata: (
            StructuredMetadataObservation | StructuredMetadataObservationDraft | None
        ) = None,
    ) -> RuntimeLibraryResolution:
        now = utc_now_iso()
        created_review = None
        requested_id = preserve_id or observation.get("library_item_id")
        existing = (
            self._resolution_for_item(session, force_library_item_id)
            if force_library_item_id
            else (self._resolution_for_item(session, requested_id) if requested_id else None)
        )
        if file_observation is None:
            file_observation = self.observe_item(observation)
        if existing is None:
            existing = self._by_source_key(session, self.source_item_key(observation, requested_id))
        if existing is None and observation.get("media_path"):
            # Upgrade folder-based keys without changing the existing edition ID.
            matches = session.exec(select(LibraryItem).join(MediaAsset)
                .where(MediaAsset.asset_kind == "video")
                .where(MediaAsset.locator == observation["media_path"])
                .where(MediaAsset.availability_status != "retired")
                .where(LibraryItem.availability_status != "retired")).all()
            if len(matches) == 1:
                existing = RuntimeLibraryResolution(matches[0].film_id, matches[0].id)
        if existing is None and file_observation is not None and review_reason is None:
            try:
                existing = self._by_file_identity(session, file_observation, observation)
            except RelinkIdentityConflict:
                review_reason = review_reason or "relink_identity_conflict"
            except RelinkCopyConflict:
                review_reason = review_reason or "relink_live_copy_conflict"

        if existing is not None:
            try:
                resolution = self._resolve_existing_identity(session, existing, observation, now)
            except RelinkIdentityConflict:
                if not preserve_scrape_state:
                    raise
                # A scan cannot adjudicate conflicting provider IDs. Preserve the
                # entire existing record and create one stable evidence review.
                from app.services.identity_review import capture_candidates, seal_source_evidence

                snapshot = capture_candidates(session, item_id=existing.library_item_id,
                    incoming=self._identities(observation), file_observation=file_observation)
                key = canonical_json_hash({"item": existing.library_item_id, "reason": "identity_conflict",
                    "incoming": snapshot["incoming_identities"], "candidates": snapshot["candidates"]})
                review = session.exec(select(IdentityReview).where(IdentityReview.review_key == key)).first()
                item = session.get(LibraryItem, existing.library_item_id)
                # Reconcile must not mark an observed conflicting item missing.
                # Observation time does not approve its incoming metadata/identity.
                item.last_seen_at = observation.get("last_seen_at") or now
                if file_observation is not None and item.availability_status == "missing":
                    item.availability_status = "available"
                    item.missing_since = None
                    for asset in session.exec(select(MediaAsset).where(MediaAsset.library_item_id == item.id)
                        .where(MediaAsset.asset_kind == "video")
                        .where(MediaAsset.locator == (observation.get("media_path") or observation.get("video_file")))).all():
                        asset.availability_status = "present"
                        asset.missing_since = None
                        session.add(asset)
                session.add(item)
                session.flush()
                if review is None:
                    review = IdentityReview(film_id=existing.film_id, library_item_id=existing.library_item_id,
                        source_instance_id=SOURCE_INSTANCE_ID, source_ref=existing.library_item_id,
                        reason_code="identity_conflict", candidate_hash=canonical_json_hash(snapshot),
                        review_key=key, candidate_snapshot=snapshot)
                    seal_source_evidence(session, review)
                    item.resolution_status = "review_required"
                    session.add(item)
                return existing
            self._update_film(session, resolution.film_id, observation, now)
            self._update_library_item(
                session, resolution.library_item_id, observation, now,
                preserve_scrape_state=preserve_scrape_state,
            )
            self._update_locator(session, resolution.library_item_id, observation, now)
        else:
            film_id, conflict = self._resolve_film(session, observation, now)
            library_item_id = f"lib_{uuid4().hex}"
            resolution = RuntimeLibraryResolution(film_id, library_item_id)
            source_key = self.source_item_key(observation, library_item_id)
            availability = self._availability(observation.get("library_status"))
            identities = self._identities(observation)
            session.add(
                LibraryItem(
                    id=library_item_id,
                    profile_id=self.local_profile_id(session),
                    film_id=film_id,
                    source_type=(
                        "local_nfo"
                        if observation.get("nfo_path") or observation.get("nfo_file")
                        else "local_folder"
                    ),
                    source_instance_id=SOURCE_INSTANCE_ID,
                    source_item_key=source_key,
                    display_name=observation.get("edition_name") or observation.get("folder_name") or observation.get("title"),
                    availability_status=availability,
                    resolution_status="review_required" if conflict or review_reason else (
                        "matched" if identities else "unresolved"
                    ),
                    added_at=observation.get("added_at") or now,
                    last_seen_at=observation.get("last_seen_at"),
                    missing_since=observation.get("missing_since"),
                    retired_at=now if availability == "retired" else None,
                    metadata_source=observation.get("metadata_source"),
                    metadata_updated_at=observation.get("metadata_updated_at"),
                    scrape_status=observation.get("scrape_status") or "pending",
                    scrape_error=observation.get("scrape_error"),
                    scraped_at=observation.get("scraped_at"),
                    match_confidence=observation.get("tmdb_confidence"),
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                LibraryItemLocatorHistory(
                    id=f"locator_{uuid4().hex}",
                    library_item_id=library_item_id,
                    source_instance_id=SOURCE_INSTANCE_ID,
                    source_item_key=source_key,
                    observed_from=now,
                    reason="runtime_discovery",
                )
            )
            if conflict or review_reason:
                from app.services.identity_review import capture_candidates

                candidate_snapshot = capture_candidates(
                    session, item_id=library_item_id, incoming=identities,
                    file_observation=file_observation,
                    candidate_item_ids=(review_context or {}).get("candidate_item_ids"),
                )
                review_payload = {
                    "film_id": film_id,
                    "library_item_id": library_item_id,
                    "source_instance_id": SOURCE_INSTANCE_ID,
                    "source_ref": library_item_id,
                    "reason_code": review_reason or "identity_conflict",
                    "candidates": conflict or {},
                }
                candidate_hash = canonical_json_hash(review_payload["candidates"])
                created_review = IdentityReview(
                        film_id=film_id,
                        library_item_id=library_item_id,
                        source_instance_id=SOURCE_INSTANCE_ID,
                        source_ref=library_item_id,
                        reason_code=review_reason or "identity_conflict",
                        candidate_hash=candidate_hash,
                        candidate_snapshot=candidate_snapshot,
                        review_key=canonical_json_hash({"item": library_item_id,
                            "reason": review_reason or "identity_conflict",
                            "incoming": candidate_snapshot["incoming_identities"],
                            "candidates": candidate_snapshot["candidates"]}),
                        created_at=now,
                        updated_at=now,
                    )
                session.add(created_review)
                sanitized_context = {
                    key: value
                    for key, value in (review_context or {}).items()
                    if key in {"candidate_count", "fingerprint_id", "source_instance_id"}
                }
                session.add(
                    EventRecord(
                        aggregate_type="library_item",
                        aggregate_id=library_item_id,
                        type="LibraryItemRelinkNeedsReview",
                        payload={"reason": review_reason or "identity_conflict", **sanitized_context},
                    )
                )

        self._sync_identities(session, resolution.film_id, observation, now)
        self._sync_assets(session, resolution, observation, now, file_observation)
        if structured_metadata is not None:
            bound_observation = (
                structured_metadata.bind(resolution.library_item_id)
                if isinstance(structured_metadata, StructuredMetadataObservationDraft)
                else structured_metadata
            )
            structured_metadata_synchronizer.sync(
                session,
                film_id=resolution.film_id,
                library_item_id=resolution.library_item_id,
                observation=bound_observation,
            )
        session.flush()
        if created_review is not None:
            from app.services.identity_review import seal_review_evidence

            seal_review_evidence(session, created_review)
        return resolution

    def _resolve_existing_identity(
        self, session: Session, existing: RuntimeLibraryResolution,
        observation: dict[str, Any], now: str,
    ) -> RuntimeLibraryResolution:
        target_id = self.identity_target(session, existing.film_id, observation)
        if target_id == existing.film_id:
            return existing

        # Late confirmation changes the edition's owner, never its item ID or files.
        item = session.get(LibraryItem, existing.library_item_id)
        item.film_id = target_id
        item.resolution_status = "matched"
        session.add(item)
        session.flush()
        # The item now points at the target; touch its former owner as well so
        # projections remove that edition even when other source editions remain.
        source_film = session.get(Film, existing.film_id)
        source_film.updated_at = now
        session.add(source_film)
        remaining = session.exec(
            select(LibraryItem.id).where(LibraryItem.film_id == existing.film_id)
        ).first()
        if remaining is None:
            self._merge_empty_film(session, existing.film_id, target_id, now)
        session.add(EventRecord(
            aggregate_type="library_item", aggregate_id=item.id,
            type="LibraryItemIdentityResolved",
            payload={"previous_film_id": existing.film_id, "film_id": target_id},
        ))
        return RuntimeLibraryResolution(target_id, item.id)

    def identity_target(self, session: Session, film_id: str, observation: dict[str, Any]) -> str:
        """Validate compatible active identities without mutating rows or files."""
        incoming = self._identities(observation)
        # Match the provider and ID together so a scan never loads every Film
        # from the same provider just to check one edition.
        targets = set(session.exec(
            select(ExternalIdentity.entity_id).where(ExternalIdentity.identity_status == "active")
            .where(or_(*(and_(ExternalIdentity.provider == provider, ExternalIdentity.external_id == value)
                        for provider, value in incoming.items())))
        )) if incoming else set()
        if len(targets) > 1:
            raise RelinkIdentityConflict("TMDB and IMDb resolve to different Films; identity review required")
        target_id = next(iter(targets), film_id)
        known: dict[str, set[str]] = {provider: {value} for provider, value in incoming.items()}
        if incoming:
            for identity in session.exec(
                select(ExternalIdentity).where(ExternalIdentity.identity_status == "active")
                .where(ExternalIdentity.entity_id.in_([film_id, target_id]))
            ).all():
                known.setdefault(identity.provider, set()).add(identity.external_id)
            if any(len(values) > 1 for values in known.values()):
                raise RelinkIdentityConflict("Conflicting Film identity; identity review required")
        if target_id != film_id:
            corrections = session.get(FilmMetadataOverride, film_id)
            if corrections is not None and corrections.values:
                raise RelinkIdentityConflict(
                    "Manual metadata corrections protect this Film; restore automatic sources "
                    "for every corrected field before moving an edition to another Film")
        return target_id

    @staticmethod
    def _merge_empty_film(session: Session, source_id: str, target_id: str, now: str) -> None:
        # Retain historical metadata/events and an alias instead of deleting a Film.
        for model in (Film, GraphEntity):
            source = session.get(model, source_id)
            source.lifecycle_status = "merged"
            source.merged_into_id = target_id
            source.updated_at = now
            session.add(source)
        for identity in session.exec(
            select(ExternalIdentity).where(ExternalIdentity.entity_id == source_id)
        ).all():
            identity.entity_id = target_id
            identity.updated_at = now
            session.add(identity)
        for state in session.exec(
            select(FilmProfileState).where(FilmProfileState.film_id == source_id)
        ).all():
            target = session.get(FilmProfileState, (state.profile_id, target_id))
            if target is None:
                target = FilmProfileState(**{**state.model_dump(), "film_id": target_id})
            else:
                target.favorite = target.favorite or state.favorite
                target.rating = target.rating if target.rating is not None else state.rating
                target.primary_item_id = target.primary_item_id or state.primary_item_id
                if state.notes and state.notes != target.notes:
                    target.notes = "\n\n".join(value for value in (target.notes, state.notes) if value)
                target.updated_at = now
            session.add(target)
        for viewing in session.exec(select(Viewing).where(Viewing.film_id == source_id)).all():
            viewing.film_id = target_id
            session.add(viewing)

    @staticmethod
    def observe_item(observation: dict[str, Any]) -> FileIdentityObservation | None:
        locator = observation.get("media_path") or observation.get("video_file")
        return observe_file(locator) if locator else None

    def sync_user_state(
        self,
        session: Session,
        film_id: str,
        *,
        profile_id: str | None = None,
        watched: bool | None = None,
        watched_at: str | None = None,
        rating: int | None = None,
        favorite: bool | None = None,
        notes: str | None = None,
        fields_set: set[str] | None = None,
    ) -> dict[str, Any] | None:
        fields_set = fields_set or set()
        if session.get(Film, film_id) is None:
            return None
        profile_id = profile_id or self.local_profile_id(session)
        now = utc_now_iso()

        profile_state = session.get(FilmProfileState, (profile_id, film_id))
        state_fields = fields_set.intersection({"favorite", "rating", "notes"})
        if profile_state is None and state_fields:
            profile_state = FilmProfileState(
                profile_id=profile_id,
                film_id=film_id,
                favorite=bool(favorite),
                rating=rating if "rating" in fields_set else None,
                notes=notes if "notes" in fields_set else None,
                created_at=now,
                updated_at=now,
            )
        elif profile_state is not None and state_fields:
            if "favorite" in fields_set and favorite is not None:
                profile_state.favorite = favorite
            if "rating" in fields_set:
                profile_state.rating = rating
            if "notes" in fields_set:
                profile_state.notes = notes
            profile_state.updated_at = now
        if profile_state is not None:
            session.add(profile_state)

        remove_manual = "watched" in fields_set and watched is False
        mark_manual = watched is True or ("watched_at" in fields_set and watched_at is not None)
        manual_viewing = None
        if remove_manual or mark_manual:
            manual_viewing = session.exec(
                select(Viewing)
                .where(Viewing.profile_id == profile_id)
                .where(Viewing.film_id == film_id)
                .where(Viewing.source == "manual")
                .where(Viewing.source_record_id == film_id)
                .order_by(Viewing.updated_at.desc(), Viewing.id.desc())
            ).first()

        if remove_manual:
            if manual_viewing is not None and manual_viewing.deleted_at is None:
                manual_viewing.deleted_at = now
                manual_viewing.updated_at = now
                session.add(manual_viewing)
        elif mark_manual:
            if manual_viewing is None:
                manual_viewing = Viewing(
                    id=f"view_{uuid4().hex}",
                    profile_id=profile_id,
                    film_id=film_id,
                    source="manual",
                    source_record_id=film_id,
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                    watched_at=now,
                )
            manual_viewing.deleted_at = None
            if "watched_at" in fields_set:
                manual_viewing.watched_at = watched_at
            manual_viewing.watched_at_precision = self._watched_at_precision(manual_viewing.watched_at)
            manual_viewing.review_status = "confirmed"
            manual_viewing.updated_at = now
            session.add(manual_viewing)

        session.flush()
        return self.derived_profile_state(session, profile_id, film_id)

    def derived_profile_state(
        self,
        session: Session,
        profile_id: str,
        film_id: str,
    ) -> dict[str, Any]:
        profile_state = session.get(FilmProfileState, (profile_id, film_id))
        viewings = session.exec(
            select(Viewing)
            .where(Viewing.profile_id == profile_id)
            .where(Viewing.film_id == film_id)
            .where(Viewing.deleted_at.is_(None))
            .order_by(Viewing.watched_at.desc(), Viewing.updated_at.desc(), Viewing.id.desc())
        ).all()
        confirmed = next((item for item in viewings if item.review_status == "confirmed"), None)
        manual = next(
            (
                item
                for item in viewings
                if item.review_status == "confirmed"
                and item.source == "manual"
                and item.source_record_id == film_id
            ),
            None,
        )
        return self.profile_state_view(film_id, profile_state, confirmed, manual is not None)

    @staticmethod
    def profile_state_view(
        film_id: str,
        profile_state: FilmProfileState | None,
        confirmed: Viewing | None,
        manual_watched: bool,
    ) -> dict[str, Any]:
        updated_values = [
            value
            for value in (
                profile_state.updated_at if profile_state else None,
                confirmed.updated_at if confirmed else None,
            )
            if value
        ]
        return {
            "film_id": film_id,
            "watched": confirmed is not None,
            "manual_watched": manual_watched,
            "watched_at": confirmed.watched_at if confirmed else None,
            "rating": profile_state.rating if profile_state else None,
            "favorite": bool(profile_state.favorite) if profile_state else False,
            "notes": profile_state.notes if profile_state else None,
            "updated_at": max(updated_values) if updated_values else None,
        }

    @staticmethod
    def source_item_key(observation: dict[str, Any], fallback: str | None = None) -> str:
        raw = (
            observation.get("media_path")
            or observation.get("folder_path")
            or observation.get("folder_name")
            or fallback
            or f"unknown-{uuid4().hex}"
        )
        return str(raw).replace("\\", "/").rstrip("/").strip()

    def _by_source_key(self, session: Session, source_key: str) -> RuntimeLibraryResolution | None:
        active_items = session.exec(
            select(LibraryItem)
            .where(LibraryItem.source_instance_id == SOURCE_INSTANCE_ID)
            .where(LibraryItem.source_item_key == source_key)
            .where(LibraryItem.availability_status != "retired")
        ).all()
        item = active_items[0] if len(active_items) == 1 else None
        if not active_items:
            histories = session.exec(
                select(LibraryItemLocatorHistory)
                .where(LibraryItemLocatorHistory.source_instance_id == SOURCE_INSTANCE_ID)
                .where(LibraryItemLocatorHistory.source_item_key == source_key)
            ).all()
            history_item_ids = sorted({history.library_item_id for history in histories})
            item = (
                session.get(LibraryItem, history_item_ids[0])
                if len(history_item_ids) == 1
                else None
            )
        if item is None:
            return None
        return RuntimeLibraryResolution(item.film_id, item.id)

    def _by_file_identity(
        self,
        session: Session,
        file_identity: FileIdentityObservation,
        observation: dict[str, Any],
    ) -> RuntimeLibraryResolution | None:
        platform_candidates = session.exec(
            select(MediaAsset)
            .where(MediaAsset.asset_kind == "video")
            .where(MediaAsset.library_item_id.is_not(None))
            .where(MediaAsset.platform_file_id == file_identity.platform_file_id)
        ).all()
        platform_ids = sorted(
            {asset.library_item_id for asset in platform_candidates if asset.library_item_id}
        )
        if platform_ids:
            return self._unique_file_match(session, platform_ids, file_identity, observation)

        fingerprint_candidates = session.exec(
            select(MediaAsset)
            .where(MediaAsset.asset_kind == "video")
            .where(MediaAsset.library_item_id.is_not(None))
            .where(MediaAsset.content_fingerprint == file_identity.content_fingerprint)
        ).all()
        item_ids = sorted(
            {asset.library_item_id for asset in fingerprint_candidates if asset.library_item_id}
        )
        if not item_ids:
            return None
        if file_identity.content_hash:
            complete_ids = sorted(
                {
                    asset.library_item_id
                    for asset in fingerprint_candidates
                    if asset.library_item_id and asset.content_hash == file_identity.content_hash
                }
            )
            if complete_ids:
                return self._unique_file_match(session, complete_ids, file_identity, observation)
        return self._unique_file_match(session, item_ids, file_identity, observation)

    def _unique_file_match(
        self,
        session: Session,
        item_ids: list[str],
        file_identity: FileIdentityObservation,
        observation: dict[str, Any],
    ) -> RuntimeLibraryResolution:
        if len(item_ids) != 1:
            raise AmbiguousRelink(file_identity, item_ids)
        resolution = self._resolution_for_item(session, item_ids[0])
        if resolution is None:
            raise AmbiguousRelink(file_identity, item_ids)
        if self.has_live_locator_conflict(session, resolution.library_item_id, observation):
            raise RelinkCopyConflict("The original locator still exists")
        if self.has_identity_conflict(session, resolution.film_id, observation):
            raise RelinkIdentityConflict("File match conflicts with the candidate film identity")
        return resolution

    @staticmethod
    def has_live_locator_conflict(
        session: Session,
        library_item_id: str,
        observation: dict[str, Any],
    ) -> bool:
        incoming = observation.get("media_path") or observation.get("video_file")
        incoming_normalized = str(incoming).replace("\\", "/") if incoming else None
        assets = session.exec(
            select(MediaAsset)
            .where(MediaAsset.library_item_id == library_item_id)
            .where(MediaAsset.asset_kind == "video")
            .where(MediaAsset.availability_status != "retired")
        ).all()
        for asset in assets:
            locator_normalized = str(asset.locator).replace("\\", "/")
            if incoming_normalized and locator_normalized == incoming_normalized:
                continue
            try:
                root = configured_root(Path(asset.locator), session=session)
                if not explicitly_absent(asset.locator, root):
                    return True
            except (OSError, ValueError):
                return True
        return False

    @staticmethod
    def _resolution_for_item(
        session: Session,
        library_item_id: str | None,
    ) -> RuntimeLibraryResolution | None:
        if not library_item_id:
            return None
        item = session.get(LibraryItem, library_item_id)
        if item is None:
            return None
        return RuntimeLibraryResolution(item.film_id, item.id)

    def has_identity_conflict(
        self,
        session: Session,
        film_id: str,
        observation: dict[str, Any],
    ) -> bool:
        for provider, external_id in self._identities(observation).items():
            film_values = session.exec(
                select(ExternalIdentity.external_id)
                .where(ExternalIdentity.entity_id == film_id)
                .where(ExternalIdentity.provider == provider)
                .where(ExternalIdentity.identity_status == "active")
            ).all()
            if film_values and external_id not in {str(value) for value in film_values}:
                return True
            owner = session.exec(
                select(ExternalIdentity)
                .where(ExternalIdentity.provider == provider)
                .where(ExternalIdentity.external_id == external_id)
                .where(ExternalIdentity.identity_status == "active")
            ).first()
            if owner is not None and owner.entity_id != film_id:
                return True
        return False

    def _resolve_film(
        self,
        session: Session,
        observation: dict[str, Any],
        now: str,
    ) -> tuple[str, dict[str, str] | None]:
        candidates: dict[str, str] = {}
        for provider, external_id in self._identities(observation).items():
            identity = session.exec(
                select(ExternalIdentity)
                .where(ExternalIdentity.provider == provider)
                .where(ExternalIdentity.external_id == external_id)
                .where(ExternalIdentity.identity_status == "active")
            ).first()
            if identity:
                candidates[provider] = identity.entity_id

        candidate_ids = set(candidates.values())
        conflict = candidates if len(candidate_ids) > 1 else None
        if len(candidate_ids) == 1:
            film_id = next(iter(candidate_ids))
            self._update_film(session, film_id, observation, now)
            return film_id, None

        film_id = f"film_{uuid4().hex}"
        session.add(
            GraphEntity(
                id=film_id,
                entity_type="film",
                lifecycle_status="active",
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            Film(
                id=film_id,
                canonical_title=str(observation.get("title_cn") or observation.get("title") or "Untitled"),
                original_title=observation.get("title"),
                release_year=self._year(observation.get("year")),
                runtime_minutes=observation.get("runtime"),
                overview=observation.get("overview") or observation.get("plot"),
                lifecycle_status="active",
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        return film_id, conflict

    def _update_film(self, session: Session, film_id: str, observation: dict[str, Any], now: str) -> None:
        film = session.get(Film, film_id)
        if film is None:
            return
        film.canonical_title = str(observation.get("title_cn") or observation.get("title") or film.canonical_title)
        film.original_title = observation.get("title") or film.original_title
        film.release_year = self._year(observation.get("year"))
        film.runtime_minutes = observation.get("runtime")
        film.overview = observation.get("overview") or observation.get("plot")
        film.updated_at = now
        session.add(film)

    def _update_library_item(
        self,
        session: Session,
        library_item_id: str,
        observation: dict[str, Any],
        now: str,
        *,
        preserve_scrape_state: bool = False,
    ) -> None:
        item = session.get(LibraryItem, library_item_id)
        if item is None:
            return
        item.display_name = observation.get("edition_name") or observation.get("folder_name") or observation.get("title") or item.display_name
        incoming_availability = self._availability(observation.get("library_status"))
        item.availability_status = (
            "ignored"
            if item.availability_status == "ignored" and incoming_availability == "available"
            else incoming_availability
        )
        item.last_seen_at = observation.get("last_seen_at") or item.last_seen_at
        item.missing_since = observation.get("missing_since")
        item.metadata_source = observation.get("metadata_source")
        item.metadata_updated_at = observation.get("metadata_updated_at")
        # A scan observes files; only a scrape command owns attempt bookkeeping.
        if not preserve_scrape_state:
            item.scrape_status = observation.get("scrape_status") or item.scrape_status
            item.scrape_error = observation.get("scrape_error")
            item.scraped_at = observation.get("scraped_at")
            item.match_confidence = observation.get("tmdb_confidence")
        elif item.scrape_status == "pending" and observation.get("scrape_status") == "matched":
            item.scrape_status = "matched"
        if self._identities(observation):
            open_review = session.exec(select(IdentityReview.id)
                .where(IdentityReview.library_item_id == item.id)
                .where(IdentityReview.status == "open")).first()
            item.resolution_status = "review_required" if open_review else "matched"
        item.retired_at = now if item.availability_status == "retired" else None
        item.updated_at = now
        session.add(item)

    def _update_locator(
        self,
        session: Session,
        library_item_id: str,
        observation: dict[str, Any],
        now: str,
    ) -> None:
        item = session.get(LibraryItem, library_item_id)
        if item is None:
            return
        source_key = self.source_item_key(observation, item.id)
        if source_key == item.source_item_key:
            current_history = session.exec(
                select(LibraryItemLocatorHistory)
                .where(LibraryItemLocatorHistory.library_item_id == library_item_id)
                .where(LibraryItemLocatorHistory.source_instance_id == SOURCE_INSTANCE_ID)
                .where(LibraryItemLocatorHistory.source_item_key == source_key)
                .order_by(LibraryItemLocatorHistory.observed_from.desc())
            ).first()
            if current_history is not None and current_history.observed_to is not None:
                current_history.observed_to = None
                current_history.reason = "runtime_restore"
                session.add(current_history)
            return
        current_history = session.exec(
            select(LibraryItemLocatorHistory)
            .where(LibraryItemLocatorHistory.library_item_id == library_item_id)
            .where(LibraryItemLocatorHistory.observed_to.is_(None))
        ).all()
        for history in current_history:
            history.observed_to = now
            session.add(history)
        existing_history = session.exec(
            select(LibraryItemLocatorHistory)
            .where(LibraryItemLocatorHistory.library_item_id == library_item_id)
            .where(LibraryItemLocatorHistory.source_instance_id == SOURCE_INSTANCE_ID)
            .where(LibraryItemLocatorHistory.source_item_key == source_key)
        ).first()
        if existing_history is None:
            session.add(
                LibraryItemLocatorHistory(
                    id=f"locator_{uuid4().hex}",
                    library_item_id=library_item_id,
                    source_instance_id=SOURCE_INSTANCE_ID,
                    source_item_key=source_key,
                    observed_from=now,
                    reason="runtime_relink",
                )
            )
        else:
            existing_history.observed_to = None
            existing_history.reason = "runtime_relink"
            session.add(existing_history)
        item.source_item_key = source_key
        incoming_availability = self._availability(observation.get("library_status"))
        item.availability_status = (
            "ignored"
            if item.availability_status == "ignored" and incoming_availability == "available"
            else incoming_availability
        )
        item.missing_since = observation.get("missing_since")
        item.updated_at = now
        session.add(item)

    def _sync_identities(self, session: Session, film_id: str, observation: dict[str, Any], now: str) -> None:
        for provider, external_id in self._identities(observation).items():
            existing = session.exec(
                select(ExternalIdentity)
                .where(ExternalIdentity.provider == provider)
                .where(ExternalIdentity.external_id == external_id)
            ).first()
            if existing is not None:
                continue
            session.add(
                ExternalIdentity(
                    id=f"identity_{uuid4().hex}",
                    entity_id=film_id,
                    provider=provider,
                    external_id=external_id,
                    identity_status="active",
                    provenance_kind=observation.get("metadata_source") or "runtime",
                    created_at=now,
                    updated_at=now,
                )
            )

    @staticmethod
    def asset_locators(observation: dict[str, Any]):
        return (
            ("library", "video", observation.get("media_path") or observation.get("video_file")),
            ("library", "nfo", observation.get("nfo_path") or observation.get("nfo_file")),
            ("library", "poster", observation.get("poster_local")),
            ("library", "backdrop", observation.get("backdrop_local")),
            ("library", "poster_thumb", observation.get("poster_thumb_local")),
            ("library", "backdrop_thumb", observation.get("backdrop_thumb_local")),
            ("film", "poster", observation.get("poster_path")),
            ("film", "backdrop", observation.get("backdrop_path")),
        )

    def _sync_assets(
        self,
        session: Session,
        resolution: RuntimeLibraryResolution,
        observation: dict[str, Any],
        now: str,
        file_observation: FileIdentityObservation | None,
    ) -> None:
        # Each owner/kind appears at most once in definitions. Keep the rows
        # in the session so retirement and reactivation use the same snapshot.
        assets = session.exec(select(MediaAsset).where(or_(
            MediaAsset.library_item_id == resolution.library_item_id,
            MediaAsset.film_id == resolution.film_id,
        ))).all()
        for owner, kind, locator_value in self.asset_locators(observation):
            if not locator_value:
                continue
            locator = str(locator_value)
            locator_hash = self._hash(locator.replace("\\", "/"))
            owner_assets = [row for row in assets if row.asset_kind == kind and (
                row.library_item_id == resolution.library_item_id
                if owner == "library" else row.film_id == resolution.film_id)]
            asset = next((row for row in owner_assets if row.normalized_locator_hash == locator_hash), None)
            for previous in owner_assets:
                if previous.normalized_locator_hash != locator_hash and previous.availability_status != "retired":
                    previous.availability_status = "retired"
                    previous.updated_at = now
                    session.add(previous)
            if asset is None:
                asset = MediaAsset(
                    id=f"asset_{uuid4().hex}",
                    library_item_id=resolution.library_item_id if owner == "library" else None,
                    film_id=resolution.film_id if owner == "film" else None,
                    asset_kind=kind,
                    locator_kind="local_path" if owner == "library" else "provider_path",
                    locator=locator,
                    normalized_locator_hash=locator_hash,
                    availability_status=(
                        "missing" if observation.get("library_status") == "missing" else (
                            "present" if owner == "library" else "unknown"
                        )
                    ),
                    source=observation.get("metadata_source") or "runtime",
                    created_at=now,
                    updated_at=now,
                )
            if owner == "library":
                if observation.get("library_status") == "missing":
                    asset.availability_status = "missing"
                elif observation.get("library_status") in {"retired", "reverted"}:
                    asset.availability_status = "retired"
                else:
                    asset.availability_status = "present"
                asset.missing_since = observation.get("missing_since")
            else:
                asset.availability_status = "unknown"
            if kind == "video":
                same_file_stat = (asset.file_size == observation.get("file_size")
                                  and asset.file_mtime == observation.get("file_mtime"))
                asset.file_size = observation.get("file_size")
                asset.file_mtime = observation.get("file_mtime")
                asset.width = observation.get("video_width")
                asset.height = observation.get("video_height")
                asset.codec = observation.get("video_codec")
                asset.bitrate = observation.get("video_bitrate")
                asset.duration_seconds = observation.get("video_duration")
                asset.fps = observation.get("video_fps")
                asset.dynamic_range = observation.get("video_dynamic_range")
                asset.bit_depth = observation.get("video_bit_depth")
                asset.stream_metadata = observation.get("audio_tracks")
                if file_observation is not None:
                    # A sampled rescan must not erase a complete hash obtained by
                    # the relink worker for the same unchanged file.
                    retained_hash = asset.content_hash if same_file_stat and (
                        asset.content_fingerprint == file_observation.content_fingerprint) else None
                    asset.platform_file_id = file_observation.platform_file_id
                    asset.content_fingerprint = file_observation.content_fingerprint
                    asset.content_hash = file_observation.content_hash or retained_hash
            elif kind == "nfo":
                asset.file_size = observation.get("nfo_size")
                asset.file_mtime = observation.get("nfo_mtime")
                asset.content_fingerprint = observation.get("nfo_fingerprint")
            asset.last_observed_at = observation.get("last_seen_at") or now
            asset.updated_at = now
            session.add(asset)

        if "video_parts" in observation:
            locators = {str(value) for value in observation["video_parts"]}
            existing_parts = [row for row in assets if row.library_item_id == resolution.library_item_id
                              and row.asset_kind == "video_part"]
            for part in existing_parts:
                part.availability_status = "present" if part.locator in locators else "retired"
                session.add(part)
            known = {part.locator for part in existing_parts}
            for locator in sorted(locators - known):
                session.add(MediaAsset(id=f"asset_{uuid4().hex}", library_item_id=resolution.library_item_id,
                    asset_kind="video_part", locator_kind="local_path", locator=locator,
                    normalized_locator_hash=self._hash(locator.replace("\\", "/")),
                    availability_status="present", source="filename", last_observed_at=now))

    @staticmethod
    def local_profile_id(session: Session) -> str:
        profile = session.exec(select(LocalProfile).where(LocalProfile.profile_key == "local")).first()
        if profile is None:
            now = utc_now_iso()
            profile = LocalProfile(
                id=f"profile_{uuid4().hex}",
                profile_key="local",
                display_name="Local Profile",
                created_at=now,
                updated_at=now,
            )
            session.add(profile)
            session.flush()
        return profile.id

    @staticmethod
    def _identities(observation: dict[str, Any]) -> dict[str, str]:
        identities = {}
        if observation.get("tmdb_id") is not None:
            identities["tmdb.movie"] = str(observation["tmdb_id"]).strip()
        if observation.get("imdb_id"):
            identities["imdb.title"] = str(observation["imdb_id"]).strip().casefold()
        return {provider: value for provider, value in identities.items() if value}

    @staticmethod
    def _availability(value: Any) -> str:
        if value == "reverted":
            return "retired"
        return value if value in {"available", "missing", "ignored", "retired"} else "available"

    @staticmethod
    def _year(value: Any) -> int | None:
        try:
            result = int(value)
        except (TypeError, ValueError):
            return None
        return result or None

    @staticmethod
    def _watched_at_precision(value: str | None) -> str:
        if not value:
            return "unknown"
        if len(value) == 4 and value.isdigit():
            return "year"
        if len(value) == 10:
            return "date"
        return "timestamp"

    @staticmethod
    def _hash(value: Any) -> str:
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


canonical_runtime_writer = CanonicalRuntimeWriter()

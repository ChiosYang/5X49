import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine, select

import app.database as database
from app.main import app

from app.canonical_models import (
    Assertion,
    Concept,
    ExternalIdentity,
    Film,
    FilmProfileState,
    FilmTitle,
    GraphEntity,
    LibraryItem,
    MediaAsset,
    Setting,
    Viewing,
)
from app.contracts.analysis_persistence import assertion_qualifier_hash, assertion_semantic_key
from app.database import configure_sqlite_engine
from app.migrations.runner import run_migrations
from app.migrations.versions.v0001_fresh_canonical_baseline import LOCAL_PROFILE_ID
from app.portability import PortabilityError, export_package, validate_package


FILM_ID = "film_11111111111111111111111111111111"
CONCEPT_ID = "concept_22222222222222222222222222222222"


class PortabilityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.database_path = self.root / "library.db"
        self.engine = create_engine(f"sqlite:///{self.database_path}")
        configure_sqlite_engine(self.engine)
        run_migrations(
            self.engine,
            self.database_path,
            app_version="portability-test",
            backup_required=False,
        )
        self._seed()

    def tearDown(self):
        self.engine.dispose()
        self._tmp.cleanup()

    def _seed(self):
        now = "2026-08-27T00:00:00+00:00"
        with Session(self.engine) as session:
            session.add(GraphEntity(id=FILM_ID, entity_type="film", created_at=now, updated_at=now))
            session.add(GraphEntity(id=CONCEPT_ID, entity_type="concept", created_at=now, updated_at=now))
            session.flush()
            session.add(
                Film(
                    id=FILM_ID,
                    canonical_title="Portable Film",
                    original_title="Portable Film",
                    release_year=2001,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                Concept(
                    id=CONCEPT_ID,
                    kind="theme",
                    canonical_key="theme:memory",
                    canonical_name="Memory",
                    created_at=now,
                    updated_at=now,
                )
            )
            # Flush the graph/profile parents before inserting rows whose
            # foreign keys are intentionally represented without ORM
            # relationships. This mirrors the layered domain writers.
            session.flush()
            session.add(
                ExternalIdentity(
                    id="identity_portable",
                    entity_id=FILM_ID,
                    provider="tmdb.movie",
                    external_id="123",
                    identity_status="active",
                    provenance_kind="tmdb",
                    provenance_ref="tmdb.movie:123",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                FilmTitle(
                    id="ftitle_portable",
                    film_id=FILM_ID,
                    locale="en",
                    title_type="canonical",
                    title="Portable Film",
                    normalized_title="portable film",
                    origin_kind="curated",
                    origin_ref="rule:portable",
                    observed_at=now,
                )
            )
            session.add(
                FilmProfileState(
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=FILM_ID,
                    favorite=True,
                    rating=5,
                    notes="A portable personal note.",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                Viewing(
                    id="viewing_portable",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=FILM_ID,
                    watched_at=now,
                    watched_at_precision="timestamp",
                    source="manual",
                    source_record_id="manual:portable",
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            qualifier_hash = assertion_qualifier_hash({})
            session.add(
                Assertion(
                    id="ast_portable",
                    subject_entity_id=FILM_ID,
                    predicate="HAS_THEME",
                    object_entity_id=CONCEPT_ID,
                    qualifiers={},
                    qualifier_hash=qualifier_hash,
                    assertion_key=assertion_semantic_key(
                        subject_entity_id=FILM_ID,
                        predicate="HAS_THEME",
                        object_entity_id=CONCEPT_ID,
                        qualifier_hash=qualifier_hash,
                    ),
                    source_scope="inferred",
                    review_status="accepted",
                    review_method="user",
                    rationale="User accepted this relationship.",
                    reviewed_by_profile_id=LOCAL_PROFILE_ID,
                    reviewed_at=now,
                    first_seen_at=now,
                    last_seen_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                LibraryItem(
                    id="lib_private",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=FILM_ID,
                    source_type="local",
                    source_instance_id="local",
                    source_item_key="C:/private/media/Portable Film/movie.mkv",
                    availability_status="available",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                MediaAsset(
                    id="media_private",
                    library_item_id="lib_private",
                    asset_kind="video",
                    locator_kind="local_path",
                    locator="C:/private/media/Portable Film/movie.mkv",
                    normalized_locator_hash="a" * 64,
                    availability_status="present",
                    source="scanner",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(Setting(key="provider_secret", value={"api_key": "secret-canary"}))
            session.commit()

    def test_repeated_exports_have_stable_digest_and_do_not_modify_database(self):
        before = hashlib.sha256(self.database_path.read_bytes()).hexdigest()
        first = export_package(
            self.root / "first.zip",
            database_engine=self.engine,
            exported_at="2026-08-27T01:00:00+00:00",
        )
        second = export_package(
            self.root / "second.zip",
            database_engine=self.engine,
            exported_at="2026-08-27T02:00:00+00:00",
        )
        self.engine.dispose()
        after = hashlib.sha256(self.database_path.read_bytes()).hexdigest()

        self.assertEqual(first["content_digest"], second["content_digest"])
        self.assertEqual(before, after)
        validated = validate_package(self.root / "first.zip")
        self.assertEqual(validated["status"], "passed")
        self.assertEqual(validated["schema_version"], 18)

    def test_package_excludes_media_settings_operational_state_and_source_refs(self):
        export_package(self.root / "portable.zip", database_engine=self.engine)
        with zipfile.ZipFile(self.root / "portable.zip") as package:
            payload = json.loads(package.read("library.json"))
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.assertNotIn("C:/private", serialized)
        self.assertNotIn("secret-canary", serialized)
        for forbidden in ("locator", "source_item_key", "origin_ref", "workflow", "job", "event"):
            self.assertNotIn(f'"{forbidden}"', serialized)
        self.assertEqual(payload["profile_states"][0]["notes"], "A portable personal note.")
        self.assertEqual(payload["assertion_decisions"][0]["review_status"], "accepted")
        self.assertEqual(payload["decision_entities"]["concepts"][0]["id"], CONCEPT_ID)

    def test_corrupt_digest_and_unsafe_zip_member_are_rejected(self):
        package_path = self.root / "valid.zip"
        export_package(package_path, database_engine=self.engine)
        corrupt_path = self.root / "corrupt.zip"
        with zipfile.ZipFile(package_path) as source, zipfile.ZipFile(corrupt_path, "w") as target:
            target.writestr("manifest.json", source.read("manifest.json"))
            target.writestr("library.json", source.read("library.json") + b" ")
        with self.assertRaisesRegex(PortabilityError, "digest"):
            validate_package(corrupt_path)

        unsafe_path = self.root / "unsafe.zip"
        with zipfile.ZipFile(unsafe_path, "w") as package:
            package.writestr("../manifest.json", b"{}")
            package.writestr("library.json", b"{}")
        with self.assertRaises(PortabilityError):
            validate_package(unsafe_path)

    def test_export_refuses_overwrite_and_non_zip_output(self):
        output = self.root / "existing.zip"
        output.write_bytes(b"existing")
        with self.assertRaisesRegex(PortabilityError, "already exists"):
            export_package(output, database_engine=self.engine)
        with self.assertRaisesRegex(PortabilityError, r"\.zip"):
            export_package(self.root / "portable.json", database_engine=self.engine)

    def test_http_portable_and_diary_csv_exports(self):
        now = "2026-08-29T10:00:00+00:00"
        formula_film_id = "film_33333333333333333333333333333333"
        with Session(self.engine) as session:
            session.add(
                ExternalIdentity(
                    id="identity_imdb_portable",
                    entity_id=FILM_ID,
                    provider="imdb.title",
                    external_id="tt0123456",
                    identity_status="active",
                    provenance_kind="tmdb",
                    provenance_ref="imdb.title:tt0123456",
                    created_at=now,
                    updated_at=now,
                )
            )
            # Rewatch on Portable Film (later date -> Rewatch="Yes")
            session.add(
                Viewing(
                    id="viewing_portable_rewatch",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=FILM_ID,
                    watched_at="2026-08-29",
                    watched_at_precision="date",
                    rating=4,
                    notes="=HYPERLINK(\"http://evil\",\"click\")",
                    source="diary",
                    source_record_id="diary:rewatch",
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                )
            )
            # Deleted viewing must be excluded from CSV
            session.add(
                Viewing(
                    id="viewing_deleted",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=FILM_ID,
                    watched_at="2026-08-30",
                    watched_at_precision="date",
                    source="diary",
                    source_record_id="diary:deleted",
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                    deleted_at=now,
                )
            )
            # Formula-prefixed title and notes
            session.add(GraphEntity(id=formula_film_id, entity_type="film", created_at=now, updated_at=now))
            session.flush()
            session.add(
                Film(
                    id=formula_film_id,
                    canonical_title="+Formula Film",
                    original_title="+Formula Film",
                    release_year=2025,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                Viewing(
                    id="viewing_formula",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=formula_film_id,
                    watched_at="2025",
                    watched_at_precision="year",
                    notes="  @SUM(1,2)",
                    source="diary",
                    source_record_id="diary:formula",
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()

        before_hash = hashlib.sha256(self.database_path.read_bytes()).hexdigest()
        client = TestClient(app)
        self.addCleanup(client.close)
        with patch.object(database, "engine", self.engine):
            zip_resp = client.get("/maintenance/exports/portable")
            self.assertEqual(zip_resp.status_code, 200)
            self.assertEqual(zip_resp.headers.get("content-type"), "application/zip")
            self.assertEqual(zip_resp.headers.get("cache-control"), "no-store")
            self.assertEqual(zip_resp.headers.get("x-content-type-options"), "nosniff")
            self.assertIn(".zip", zip_resp.headers.get("content-disposition", ""))
            http_zip = self.root / "http-portable.zip"
            http_zip.write_bytes(zip_resp.content)
            validated = validate_package(http_zip)
            self.assertEqual(validated["status"], "passed")
            self.assertEqual(validated["schema_version"], 18)

            csv_resp = client.get("/maintenance/exports/diary.csv")
            self.assertEqual(csv_resp.status_code, 200)
            self.assertTrue(csv_resp.headers.get("content-type", "").startswith("text/csv"))
            self.assertEqual(csv_resp.headers.get("cache-control"), "no-store")
            self.assertEqual(csv_resp.headers.get("x-content-type-options"), "nosniff")
            self.assertTrue(csv_resp.content.startswith(b"\xef\xbb\xbf"))

        self.engine.dispose()
        after_hash = hashlib.sha256(self.database_path.read_bytes()).hexdigest()
        self.assertEqual(before_hash, after_hash)

        raw_text = csv_resp.content.decode("utf-8-sig")
        self.assertNotIn("C:/private", raw_text)
        self.assertNotIn("secret-canary", raw_text)
        rows = list(csv.DictReader(io.StringIO(raw_text)))
        self.assertEqual(len(rows), 3)  # deleted viewing excluded

        by_date = {row["WatchedDate"]: row for row in rows}
        self.assertEqual(by_date["2026-08-29"]["Title"], "Portable Film")
        self.assertEqual(by_date["2026-08-29"]["Rewatch"], "Yes")
        self.assertEqual(by_date["2026-08-29"]["Rating"], "4")
        self.assertEqual(by_date["2026-08-29"]["FilmRating"], "5")
        self.assertEqual(by_date["2026-08-29"]["Favorite"], "Yes")
        self.assertEqual(by_date["2026-08-29"]["TMDB_ID"], "123")
        self.assertEqual(by_date["2026-08-29"]["IMDb_ID"], "tt0123456")
        self.assertTrue(by_date["2026-08-29"]["Review"].startswith("'="))

        self.assertEqual(by_date["2026-08-27"]["Rewatch"], "")
        self.assertEqual(by_date["2025"]["Title"], "'+Formula Film")
        self.assertEqual(by_date["2025"]["WatchedDatePrecision"], "year")
        self.assertTrue(by_date["2025"]["Review"].startswith("'  @SUM"))

    def test_diary_csv_on_empty_database_is_strictly_read_only(self):
        empty_db = self.root / "empty.db"
        empty_engine = create_engine(f"sqlite:///{empty_db}")
        configure_sqlite_engine(empty_engine)
        run_migrations(empty_engine, empty_db, app_version="portability-test", backup_required=False)
        empty_engine.dispose()
        before = hashlib.sha256(empty_db.read_bytes()).hexdigest()
        client = TestClient(app)
        self.addCleanup(client.close)
        try:
            with patch.object(database, "engine", empty_engine):
                resp = client.get("/maintenance/exports/diary.csv")
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.content.startswith(b"\xef\xbb\xbf"))
            rows = list(csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"))))
            self.assertEqual(rows, [])
        finally:
            empty_engine.dispose()
        after = hashlib.sha256(empty_db.read_bytes()).hexdigest()
        self.assertEqual(before, after)

    def test_csv_rewatch_normalizes_timestamp_utc_offsets(self):
        tz_film_id = "film_44444444444444444444444444444444"
        now = "2026-08-29T12:00:00+00:00"
        with Session(self.engine) as session:
            session.add(GraphEntity(id=tz_film_id, entity_type="film", created_at=now, updated_at=now))
            session.flush()
            session.add(
                Film(
                    id=tz_film_id,
                    canonical_title="Timezone Film",
                    original_title="Timezone Film",
                    release_year=2026,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            # 2026-08-29T01:00:00+08:00 == 2026-08-28T17:00:00Z (chronologically EARLIER,
            # even though lexicographically later than 2026-08-28T23:00:00+00:00).
            session.add(
                Viewing(
                    id="viewing_tz_earlier",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=tz_film_id,
                    watched_at="2026-08-29T01:00:00+08:00",
                    watched_at_precision="timestamp",
                    notes="Earlier in UTC",
                    source="diary",
                    source_record_id="diary:tz-1",
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                Viewing(
                    id="viewing_tz_later",
                    profile_id=LOCAL_PROFILE_ID,
                    film_id=tz_film_id,
                    watched_at="2026-08-28T23:00:00+00:00",
                    watched_at_precision="timestamp",
                    notes="Later in UTC",
                    source="diary",
                    source_record_id="diary:tz-2",
                    review_status="confirmed",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()

        client = TestClient(app)
        self.addCleanup(client.close)
        with patch.object(database, "engine", self.engine):
            resp = client.get("/maintenance/exports/diary.csv")
        self.assertEqual(resp.status_code, 200)
        rows = [
            row for row in csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig")))
            if row["Title"] == "Timezone Film"
        ]
        by_review = {row["Review"]: row for row in rows}
        self.assertEqual(by_review["Earlier in UTC"]["Rewatch"], "")
        self.assertEqual(by_review["Later in UTC"]["Rewatch"], "Yes")

    def test_http_exports_enforce_size_limit_and_return_503_on_errors(self):
        import app.portability as portability_module

        client = TestClient(app)
        self.addCleanup(client.close)
        with patch.object(database, "engine", self.engine), patch.object(
            portability_module, "MAX_PACKAGE_MEMBER_BYTES", 64
        ):
            oversize = client.get("/maintenance/exports/portable")
        self.assertEqual(oversize.status_code, 503)
        self.assertEqual(oversize.json(), {"detail": {"code": "export_unavailable"}})

        with patch("app.api.exports.build_diary_csv_bytes", side_effect=PortabilityError("boom")):
            csv_err = client.get("/maintenance/exports/diary.csv")
        self.assertEqual(csv_err.status_code, 503)
        self.assertEqual(csv_err.json(), {"detail": {"code": "export_unavailable"}})


if __name__ == "__main__":
    unittest.main()

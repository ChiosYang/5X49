import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlmodel import Session, create_engine, select
from app import database
import app.services.library as library_module
import app.services.event_store as event_module
from app.canonical_models import FilmProfileState, LibraryItem, LibraryItemLocatorHistory, MediaAsset, Setting
from app.database import configure_sqlite_engine
from app.migrations.runner import run_migrations
from app.services.library import library_manager, LibraryManager
from app.services.library_sync import library_sync_service
from app.services.scanner import NFOScanner


class LibraryEditionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        roots_patch = patch("app.services.settings.get_media_dirs", return_value=[str(self.root)])
        roots_patch.start()
        self.addCleanup(roots_patch.stop)
        self.folder = self.root / "Blade.Runner.1982"
        self.folder.mkdir()
        path = self.root / "library.db"
        self.engine = create_engine(f"sqlite:///{path}")
        configure_sqlite_engine(self.engine)
        run_migrations(self.engine, path, backup_required=False)
        self.patches = [patch.object(module, "engine", self.engine) for module in (database, library_module, event_module)]
        for item in self.patches: item.start()
        self.probe = patch("app.services.scanner.video_probe_service.probe", return_value={})
        self.probe.start()

    def tearDown(self):
        self.probe.stop()
        for item in self.patches: item.stop()
        self.engine.dispose()
        self.tmp.cleanup()

    def video(self, name):
        path = self.folder / name
        path.write_bytes(name.encode())
        return path

    def shared_nfo(self):
        (self.folder / "movie.nfo").write_text("<movie><title>Blade Runner</title><year>1982</year><tmdbid>78</tmdbid></movie>")

    def test_same_folder_editions_and_extras_are_distinct_and_repeatable(self):
        self.video("Blade.Runner.1982.Final.Cut.mkv")
        self.video("Blade.Runner.1982.Theatrical.mp4")
        self.video("Blade.Runner.1982.trailer.mkv")
        self.video("Blade.Runner.1982.sample.mp4")
        self.shared_nfo()
        first = library_sync_service.reconcile(str(self.root))
        self.assertEqual((first["scanned"], first["added"]), (2, 2))
        films = library_manager.list_films()
        self.assertEqual(len(films), 1)
        film = library_manager.get_film(films[0]["id"])
        ids = {item["id"] for item in film["editions"]}
        self.assertEqual(len(ids), 2)
        self.assertEqual(len({item["display_name"] for item in film["editions"]}), 2)
        second = library_sync_service.reconcile(str(self.root))
        self.assertEqual((second["added"],second["missing"]), (0,0))
        self.assertEqual({item["id"] for item in library_manager.get_film(film["id"])["editions"]}, ids)
        # Scan receipts must use this fixture database too, never the developer
        # default database behind app.database.engine.
        with Session(self.engine) as session:
            receipt = session.get(Setting, "media_scan_status")
            self.assertIsNotNone(receipt)
            self.assertEqual(receipt.value["last_result"], second)

    def test_matching_nfo_does_not_leak_to_other_video(self):
        first = self.video("Crash.1996.mkv")
        self.video("Crash.2005.mkv")
        first.with_suffix(".nfo").write_text("<movie><title>Crash</title><year>1996</year><tmdbid>884</tmdbid></movie>")
        observations = NFOScanner(str(self.root)).scan_folder_editions_observed(self.folder)
        by_file = {item.film["video_file"]:item.film for item in observations}
        self.assertEqual(by_file["Crash.1996.mkv"]["tmdb_id"], "884")
        self.assertNotIn("tmdb_id",by_file["Crash.2005.mkv"])

    def test_probe_cache_follows_primary_edition_and_skips_hidden_films(self):
        self.video("Blade.Runner.Final.Cut.mkv")
        self.video("Blade.Runner.Theatrical.mkv")
        self.shared_nfo()
        library_sync_service.reconcile(str(self.root))
        film = library_manager.list_films()[0]
        editions = library_manager.get_film(film["id"])["editions"]
        self.assertEqual(len(editions), 2)
        for edition in editions:
            library_manager.select_primary_item(film["id"], edition["id"])
            old = library_manager.get_film_operation_context(film["id"])
            cache = library_sync_service._video_probe_cache()
            self.assertEqual(set(cache), {old["media_path"]})
            for field, value in cache[old["media_path"]].items():
                self.assertEqual(value, old[field], field)
        for edition in editions:
            library_manager.ignore_item(edition["id"])
        self.assertEqual(library_sync_service._video_probe_cache(), {})

    def test_retired_locator_does_not_capture_a_new_film_at_reused_path(self):
        video = self.video("Film.mkv")
        self.shared_nfo()
        old = library_sync_service.scan_folder(self.folder)
        item_id = old["primary_item"]["id"]
        with Session(self.engine) as session:
            item = session.get(LibraryItem, item_id)
            item.source_item_key = str(self.folder.resolve())
            asset = session.exec(select(MediaAsset).where(MediaAsset.library_item_id == item_id)
                .where(MediaAsset.asset_kind == "video")).one()
            asset.availability_status = "retired"
            for history in session.exec(select(LibraryItemLocatorHistory)
                .where(LibraryItemLocatorHistory.library_item_id == item_id)).all():
                history.source_item_key = str(self.folder.resolve())
                session.add(history)
            session.add(item); session.add(asset); session.commit()
        video.rename(self.root / "archived-film.mkv")
        video.write_bytes(b"a different film now occupies this historical path")
        (self.folder / "movie.nfo").write_text("<movie><title>Le Samourai</title><year>1967</year><tmdbid>5511</tmdbid></movie>")
        new = library_sync_service.scan_folder(self.folder)
        self.assertNotEqual(new["id"], old["id"])
        self.assertNotEqual(new["primary_item"]["id"], item_id)
        self.assertEqual(new["identities"]["tmdb"], "5511")

    def test_split_parts_are_one_edition_and_noncontiguous_parts_are_separate(self):
        self.video("Film.1982.CD1.mkv"); self.video("Film.1982.CD2.mkv")
        self.shared_nfo()
        film = library_sync_service.scan_folder(self.folder)
        self.assertEqual(len(film["editions"]), 1)
        self.assertEqual(film["primary_item"]["video"]["part_files"], ["Film.1982.CD1.mkv","Film.1982.CD2.mkv"])
        self.video("Other.Disc2.mkv"); self.video("Other.Disc4.mkv")
        self.assertEqual(len(NFOScanner(str(self.root)).scan_folder_editions_observed(self.folder)),3)

    def test_refresh_targets_requested_video_and_legacy_key_keeps_id(self):
        self.video("Blade.Runner.1982.Final.mkv"); self.shared_nfo()
        film = library_sync_service.scan_folder(self.folder)
        old_id = film["primary_item"]["id"]
        with Session(self.engine) as session:
            old = session.get(LibraryItem, old_id)
            old.source_item_key = str(self.folder.resolve())
            old.scraped_at = "2026-10-01T12:00:00Z"
            old.match_confidence = 97
            session.add(old); session.commit()
        self.video("Blade.Runner.1982.Theatrical.mkv")
        result = library_sync_service.reconcile(str(self.root))
        self.assertEqual(result["added"],1)
        film = library_manager.get_film(film["id"])
        self.assertIn(old_id,{item["id"] for item in film["editions"]})
        other = next(item for item in film["editions"] if item["id"] != old_id)
        library_sync_service.refresh_item(other["id"])
        refreshed = library_manager.get_film(film["id"])
        self.assertEqual(next(item for item in refreshed["editions"] if item["id"] == other["id"])["video"]["file_name"],"Blade.Runner.1982.Theatrical.mkv")
        original = next(item for item in refreshed["editions"] if item["id"] == old_id)
        self.assertEqual((original["metadata"]["scraped_at"],original["metadata"]["match_confidence"]),("2026-10-01T12:00:00Z",97))

    def test_default_is_stable_and_explicit_selection_persists_with_fallback(self):
        self.video("Blade.Runner.1982.Final.mkv"); self.video("Blade.Runner.1982.Theatrical.mkv"); self.shared_nfo()
        film = library_sync_service.scan_folder(self.folder)
        first = film["primary_item"]["id"]
        second = next(item["id"] for item in film["editions"] if item["id"] != first)
        with Session(self.engine) as session:
            item = session.get(LibraryItem,second); item.last_seen_at = "2099-01-01"; session.add(item); session.commit()
        self.assertEqual(library_manager.get_film(film["id"])["primary_item"]["id"],first)
        library_manager.select_primary_item(film["id"],second)
        library_sync_service.reconcile(str(self.root))
        self.assertEqual(LibraryManager().get_film(film["id"])["primary_item"]["id"],second)
        library_manager.ignore_item(second)
        self.assertEqual(library_manager.get_film(film["id"])["primary_item"]["id"],first)
        with self.assertRaises(ValueError): library_manager.select_primary_item(film["id"],second)
        with self.assertRaises(LookupError): library_manager.select_primary_item("film_"+"f"*32,first)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(FilmProfileState)).one().primary_item_id,second)

    def test_explicit_available_nfo_only_preference_is_respected(self):
        self.video("Blade.Runner.1982.mkv"); self.shared_nfo()
        film=library_sync_service.scan_folder(self.folder)
        library_manager.add_observations([{"title":"Blade Runner","tmdb_id":"78",
            "folder_path":str(self.root/"nfo-only"),"library_status":"available"}])
        detail=library_manager.get_film(film["id"])
        nfo=next(item for item in detail["editions"] if not item["video"])
        selected=library_manager.select_primary_item(film["id"],nfo["id"])
        self.assertEqual(selected["primary_item"]["id"],nfo["id"])

    def test_extras_subdirectories_are_skipped_without_hiding_collection_categories_or_real_films(self):
        import shutil
        from contextlib import contextmanager
        from watchfiles import Change
        from app.services import scanner as scanner_mod
        from app.services.watcher import _RootWatcher

        # Main movie folder with nested Blu-ray featurettes, intermediate-folder extras, and context extras.
        self.video("Blade.Runner.1982.mkv")
        self.shared_nfo()
        nested_featurettes = self.folder / "Featurettes" / "Dangerous Days"
        nested_featurettes.mkdir(parents=True)
        (nested_featurettes / "Part 1 Making Of.mkv").write_bytes(b"bonus1")
        (self.folder / "Featurettes" / "Deleted Scene.mkv").write_bytes(b"bonus2")
        disc_extras = self.folder / "Disc 1" / "Extras"
        disc_extras.mkdir(parents=True)
        (disc_extras / "Interview.mkv").write_bytes(b"disc-extra")
        for sub in ("Extras", "Behind_The_Scenes", "Deleted Scenes", "Shorts", "Trailers"):
            extra_dir = self.folder / sub
            extra_dir.mkdir()
            (extra_dir / f"{sub}.mkv").write_bytes(b"extra")

        # Top-level collection category ("Shorts/") and nested collection ("Collection/Shorts/")
        # with real movies inside must still be scanned, even with loose videos at root/Collection.
        (self.root / "Unorganized.2020.mkv").write_bytes(b"root-video")
        short_film_dir = self.root / "Shorts" / "La Jetee (1962)"
        short_film_dir.mkdir(parents=True)
        (short_film_dir / "La.Jetee.1962.mkv").write_bytes(b"la-jetee")
        (short_film_dir / "movie.nfo").write_text(
            "<movie><title>La Jetee</title><year>1962</year><tmdbid>662</tmdbid></movie>"
        )
        nested_collection = self.root / "Collection"
        nested_collection.mkdir()
        (nested_collection / "Loose.Collection.2021.mkv").write_bytes(b"loose-col")
        nested_short = nested_collection / "Shorts" / "1960s" / "Night and Fog (1956)"
        nested_short.mkdir(parents=True)
        (nested_short / "Night.and.Fog.1956.mkv").write_bytes(b"night-and-fog")
        (nested_short / "movie.nfo").write_text(
            "<movie><title>Night and Fog</title><year>1956</year><tmdbid>981</tmdbid></movie>"
        )

        # Real movie whose folder title contains an extras word + year, plus root and nested NFO films named Trailers.
        titled_extras = self.root / "Extras (2005)"
        titled_extras.mkdir()
        (titled_extras / "Extras.2005.mkv").write_bytes(b"real-extras")
        root_trailers_film = self.root / "Trailers"
        root_trailers_film.mkdir()
        (root_trailers_film / "Trailers.mkv").write_bytes(b"real-trailers")
        (root_trailers_film / "movie.nfo").write_text(
            "<movie><title>Trailers</title><year>2024</year><tmdbid>999001</tmdbid></movie>"
        )
        director_dir = self.root / "Director"
        nested_trailers_film = director_dir / "Trailers"
        nested_trailers_film.mkdir(parents=True)
        (director_dir / "Director.Loose.2022.mkv").write_bytes(b"dir-loose")
        (nested_trailers_film / "Director.Trailers.mkv").write_bytes(b"dir-trailers")
        (nested_trailers_film / "MOVIE.NFO").write_text(
            "<movie><title>Trailers</title><year>2023</year><tmdbid>999002</tmdbid></movie>"
        )

        scanner = NFOScanner(str(self.root))
        scanned = scanner.scan_observed()
        scanned_files = {item.film["video_file"] for item in scanned}
        self.assertEqual(
            scanned_files,
            {
                "Blade.Runner.1982.mkv",
                "Unorganized.2020.mkv",
                "La.Jetee.1962.mkv",
                "Loose.Collection.2021.mkv",
                "Night.and.Fog.1956.mkv",
                "Extras.2005.mkv",
                "Trailers.mkv",
                "Director.Loose.2022.mkv",
                "Director.Trailers.mkv",
            },
        )
        # Direct helper & folder scans (exercising _has_movie_ancestor fallback and symlinked NFO rejection).
        from app.services.scanner import is_extras_directory

        self.assertTrue(is_extras_directory(disc_extras, self.root))
        self.assertFalse(is_extras_directory(nested_trailers_film, self.root))
        linked_nfo = nested_trailers_film / "MOVIE.NFO"
        with patch("app.services.scanner.is_link", side_effect=lambda p: Path(p) == linked_nfo):
            self.assertTrue(is_extras_directory(nested_trailers_film, self.root))
        # Simulate a subdirectory becoming a link after enumeration but before opening.
        decade_dir = nested_collection / "Shorts" / "1960s"
        decade_checks = 0

        def _link_after_queue(path):
            nonlocal decade_checks
            if Path(path) == decade_dir:
                decade_checks += 1
                return decade_checks > 1
            return False

        with patch("app.services.scanner.is_link", side_effect=_link_after_queue):
            self.assertTrue(is_extras_directory(nested_collection / "Shorts", self.root))
        self.assertGreaterEqual(decade_checks, 2)

        # Transient PermissionError in an extras-named collection subtree must propagate so
        # scanner records permission_denied and watcher retains its previous snapshot.
        real_open = scanner_mod._open_safe_scandir

        @contextmanager
        def _deny_decade(folder_arg, root_arg):
            if Path(folder_arg) in {decade_dir, root_trailers_film}:
                raise PermissionError("unreadable")
            with real_open(folder_arg, root_arg) as entries:
                yield entries

        with patch("app.services.scanner._open_safe_scandir", side_effect=_deny_decade):
            with self.assertRaises(PermissionError):
                is_extras_directory(nested_collection / "Shorts", self.root)
            with patch("app.services.watcher._open_safe_scandir", side_effect=_deny_decade):
                with self.assertRaises(PermissionError):
                    _RootWatcher()._build_snapshot(self.root)
            denied_scanner = NFOScanner(str(self.root))
            denied_files = {item.film["video_file"] for item in denied_scanner.scan_observed()}
            self.assertIn("Blade.Runner.1982.mkv", denied_files)
            self.assertIn("Extras.2005.mkv", denied_files)
            self.assertIn("La.Jetee.1962.mkv", denied_files)
            self.assertEqual(
                {(err["directory"], err["code"]) for err in denied_scanner.errors},
                {
                    (str(root_trailers_film.relative_to(self.root)), "permission_denied"),
                    (str(decade_dir.relative_to(self.root)), "permission_denied"),
                },
            )

        # Main scanner and watcher traversal loops must also refuse a queued directory swapped to a link.
        queued_link_calls = 0

        def _swap_dir_to_link(path):
            nonlocal queued_link_calls
            if Path(path) == titled_extras:
                queued_link_calls += 1
                return queued_link_calls > 1
            return False

        with (
            patch("app.services.scanner.is_link", side_effect=_swap_dir_to_link),
            patch("app.services.watcher.is_link", side_effect=_swap_dir_to_link),
        ):
            swapped_scanner = NFOScanner(str(self.root))
            swapped_files = {item.film["video_file"] for item in swapped_scanner.scan_observed()}
            self.assertNotIn("Extras.2005.mkv", swapped_files)
            self.assertTrue(any(err["code"] == "scan_failed" for err in swapped_scanner.errors))
            queued_link_calls = 0
            with self.assertRaises(ValueError):
                _RootWatcher()._build_snapshot(self.root)
        self.assertEqual(scanner.scan_folder_editions_observed(nested_featurettes), [])
        self.assertEqual(scanner.scan_folder_editions_observed(disc_extras), [])
        self.assertIsNone(scanner.scan_folder_observed(self.folder / "Extras"))
        self.assertEqual(len(scanner.scan_folder_editions_observed(nested_short)), 1)
        self.assertEqual(len(scanner.scan_folder_editions_observed(nested_trailers_film)), 1)

        # Watcher snapshot, ignore filter, and deletion events for previously tracked Trailers/ film.
        watcher = _RootWatcher()
        snapshot = watcher._build_snapshot(self.root)
        watcher._path_types = {p: val[2] for p, val in snapshot.items()}
        self.assertNotIn(str(nested_featurettes.resolve()), snapshot)
        self.assertNotIn(str(disc_extras.resolve()), snapshot)
        self.assertNotIn(str((self.folder / "Extras").resolve()), snapshot)
        self.assertIn(str(short_film_dir.resolve()), snapshot)
        self.assertIn(str(nested_short.resolve()), snapshot)
        self.assertIn(str(root_trailers_film.resolve()), snapshot)
        self.assertIn(str(nested_trailers_film.resolve()), snapshot)
        self.assertTrue(watcher._is_ignored_path(nested_featurettes / "Part 1 Making Of.mkv"))
        self.assertTrue(watcher._is_ignored_path(disc_extras / "Interview.mkv"))
        self.assertTrue(watcher._is_ignored_path(self.folder / "Extras" / "Extras.mkv"))
        self.assertFalse(watcher._is_ignored_path(short_film_dir / "La.Jetee.1962.mkv"))
        self.assertFalse(watcher._is_ignored_path(nested_short / "Night.and.Fog.1956.mkv"))

        # Deleting the previously tracked Trailers/ real-film folder must still pass _watch_filter.
        deleted_video = root_trailers_film / "Trailers.mkv"
        shutil.rmtree(root_trailers_film)
        self.assertTrue(watcher._watch_filter(Change.deleted, str(root_trailers_film)))
        self.assertTrue(watcher._watch_filter(Change.deleted, str(deleted_video)))

    def test_per_video_nfo_prefers_exact_case_match_and_avoids_ambiguous_fallback(self):
        scanner = NFOScanner(str(self.root))
        folder = self.root / "CasePair"
        folder.mkdir()
        upper_nfo = folder / "Film.nfo"
        lower_nfo = folder / "film.nfo"
        solo_nfo = folder / "SOLO.NFO"

        with (
            patch.object(Path, "iterdir", return_value=[lower_nfo, upper_nfo]),
            patch.object(scanner, "_safe_file", return_value=True),
            patch.object(scanner, "_find_video_groups", return_value=[[folder / "Film.mkv"], [folder / "film.mkv"]]),
        ):
            upper_match = scanner._find_nfo_file(folder, folder / "Film.mkv")
            lower_match = scanner._find_nfo_file(folder, folder / "film.mkv")
            self.assertIsNotNone(upper_match)
            self.assertIsNotNone(lower_match)
            self.assertEqual(upper_match.name, "Film.nfo")
            self.assertEqual(lower_match.name, "film.nfo")
            self.assertIsNone(scanner._find_nfo_file(folder, folder / "FILM.mkv"))

        # Ambiguous case-folded per-video or shared movie.nfo matches must stay None even in a single-video folder.
        with (
            patch.object(Path, "iterdir", return_value=[lower_nfo, upper_nfo]),
            patch.object(scanner, "_safe_file", return_value=True),
            patch.object(scanner, "_find_video_groups", return_value=[[folder / "FILM.mkv"]]),
        ):
            self.assertIsNone(scanner._find_nfo_file(folder, folder / "FILM.mkv"))

        with (
            patch.object(Path, "iterdir", return_value=[folder / "Movie.nfo", folder / "MOVIE.NFO"]),
            patch.object(scanner, "_safe_file", return_value=True),
            patch.object(scanner, "_find_video_groups", return_value=[[folder / "Solo.mkv"]]),
        ):
            self.assertIsNone(scanner._find_nfo_file(folder, folder / "Solo.mkv"))

        with (
            patch.object(Path, "iterdir", return_value=[solo_nfo]),
            patch.object(scanner, "_safe_file", return_value=True),
            patch.object(scanner, "_find_video_groups", return_value=[[folder / "Solo.mkv"], [folder / "Other.mkv"]]),
        ):
            solo_match = scanner._find_nfo_file(folder, folder / "Solo.mkv")
            self.assertIsNotNone(solo_match)
            self.assertEqual(solo_match.name, "SOLO.NFO")

        # On case-sensitive filesystems (e.g. Linux), verify full scan returns distinct metadata per edition.
        probe = self.root / "CaseProbe"
        probe.mkdir()
        (probe / "Probe.txt").write_text("a")
        if not (probe / "probe.txt").exists():
            (folder / "Film.mkv").write_bytes(b"upper-video")
            (folder / "film.mkv").write_bytes(b"lower-video")
            upper_nfo.write_text("<movie><title>Upper Film</title><year>2001</year><tmdbid>1001</tmdbid></movie>")
            lower_nfo.write_text("<movie><title>Lower Film</title><year>2002</year><tmdbid>1002</tmdbid></movie>")
            observed = scanner.scan_folder_editions_observed(folder)
            by_video = {item.film["video_file"]: item.film["title"] for item in observed}
            self.assertEqual(by_video, {"Film.mkv": "Upper Film", "film.mkv": "Lower Film"})

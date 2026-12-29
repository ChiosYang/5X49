import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.main import app
from app.models import FilmMetadataOverride, FilmExternalScore
from app.services.projections import ProjectionReader, ProjectionUnavailable
from app.services.viewings import viewing_manager
from app.services.library import library_manager
from app.services.user_state import film_profile_state_manager
import test_projections as fixtures


class LibraryFilterTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ProjectionTests()
        self.fixture.setUp()
        self.engine = self.fixture.engine
        self.observations = []
        for title, year, runtime, seconds in (
            ("Range Alpha", 1999, 90, None),
            ("Range Beta", 2001, 120, None),
            ("Range Measured", 2000, 120, 5401),
            ("Range Unknown", None, None, None),
            ("Range Zero", 2000, 80, 0),
            ("Range Negative", 2000, 0, -1),
        ):
            self.observations.append({**self.fixture._observation(title), "year": year,
                "runtime": runtime, "video_duration": seconds, "scrape_status": "matched"})
        library_manager.add_observations(self.observations)
        self.ids = {film["title"]: film["id"] for film in library_manager.list_films()}
        for name, watched in (("Range Alpha", True), ("Range Beta", False)):
            film_profile_state_manager.upsert(self.ids[name], favorite=True, watched=watched,
                rating=3 if watched else 5, fields_set={"favorite", "watched", "rating"})

    def tearDown(self):
        self.fixture.tearDown()

    def titles(self, **query):
        return [item["title"] for item in library_manager.film_page(**query)["items"]]

    def test_page_readiness_is_checked_once_per_snapshot_and_only_as_needed(self):
        self.engine.dispose()  # Start with one fresh pooled connection.
        with patch.object(ProjectionReader, "_require", wraps=ProjectionReader._require) as require:
            self.assertEqual(len(self.titles()), 6)
            self.assertEqual(len(self.titles(query="  ")), 6)
            self.assertEqual(self.titles(query="alpha"), ["Range Alpha"])
            self.assertEqual(self.titles(query="Range Beta", rank_exact=True), ["Range Beta"])
            self.assertEqual([call.args[1] for call in require.call_args_list], ["library", "search"])

    def test_page_readiness_follows_same_connection_and_external_commits(self):
        self.assertEqual(len(self.titles(query="Range")), 6)
        with self.engine.begin() as writer:
            writer.exec_driver_sql("UPDATE projection_state SET status='rebuilding' WHERE name='search'")
        self.assertEqual(len(self.titles()), 6)
        with self.assertRaises(ProjectionUnavailable):
            self.titles(query="Range")
        with closing(sqlite3.connect(self.fixture.database_path)) as other:
            other.execute("UPDATE projection_state SET status='ready' WHERE name='search'")
            other.commit()
            self.assertEqual(len(self.titles(query="Range")), 6)
            other.execute("UPDATE projection_state SET projection_version='outdated' WHERE name='library'")
            other.commit()
            with self.assertRaises(ProjectionUnavailable):
                self.titles()
            with self.assertRaises(ProjectionUnavailable):
                self.titles(query="Range")

    def test_pagination_counts_follow_writes_and_payloads_are_independent(self):
        first = library_manager.film_page(limit=1)
        first["items"][0]["profile_state"]["favorite"] = False
        self.assertTrue(library_manager.film_page(limit=1)["items"][0]["profile_state"]["favorite"])
        self.assertEqual((first["library_total"], first["metadata_reviews"]), (6, 0))
        with self.engine.connect(), self.engine.begin() as writer:
            writer.exec_driver_sql("UPDATE library_film_read_model SET visible=0 WHERE film_id=?",
                                   (self.ids["Range Alpha"],))
            writer.exec_driver_sql("UPDATE library_film_read_model SET payload="
                "json_set(payload,'$.primary_item.metadata.scrape_status','needs_review') WHERE film_id=?",
                (self.ids["Range Beta"],))
        for _ in range(3):
            page = library_manager.film_page(metadata_status="needs_review", limit=1, offset=100)
            self.assertEqual((page["library_total"], page["metadata_reviews"], page["total"]), (5, 1, 1))
            self.assertEqual(page["items"][0]["title"], "Range Beta")
        self.assertEqual(library_manager.film_page()["total"], 5)
        self.assertEqual(library_manager.film_page()["items"], library_manager.list_films())

    def test_all_conditions_intersect_before_count_pagination_and_sort(self):
        result = library_manager.film_page(query="RANGE", filter="watched", favorite=True,
            duration_min=90, duration_max=120, year_min=1999, year_max=2001,
            rating_min=3, rating_max=4,
            sort="duration", direction="desc", limit=1, offset=100)
        self.assertEqual((result["total"], result["library_total"], result["offset"]), (1, 6, 0))
        self.assertEqual(result["items"][0]["id"], self.ids["Range Alpha"])
        self.assertEqual(self.titles(filter="unwatched", favorite=True), ["Range Beta"])
        self.assertEqual(self.titles(filter="favorite"), ["Range Alpha", "Range Beta"])
        self.assertEqual(self.titles(query="%_"), [])
        self.assertEqual(self.titles(query="absent", duration_min=1), [])
        # An arbitrary offset within the last page is clamped to its start.
        page = library_manager.film_page(query="Range", limit=4, offset=5)
        self.assertEqual((page["offset"], page["total"], len(page["items"])), (4, 6, 2))

    def test_inclusive_one_sided_ranges_unknowns_and_second_precision(self):
        self.assertEqual(self.titles(duration_min=90, duration_max=90), ["Range Alpha"])
        self.assertEqual(self.titles(duration_min=90, duration_max=91), ["Range Alpha", "Range Measured"])
        self.assertEqual(self.titles(duration_max=80), ["Range Zero"])
        self.assertEqual(self.titles(duration_min=120), ["Range Beta"])
        self.assertEqual(self.titles(year_min=1999, year_max=1999), ["Range Alpha"])
        self.assertEqual(self.titles(year_max=1999), ["Range Alpha"])
        self.assertEqual(self.titles(year_min=2001), ["Range Beta"])
        for direction in ("asc", "desc"):
            titles = self.titles(sort="duration", direction=direction)
            self.assertEqual(set(titles[-2:]), {"Range Negative", "Range Unknown"})
            known = ["Range Zero", "Range Alpha", "Range Measured", "Range Beta"]
            self.assertEqual(titles[:-2], known if direction == "asc" else known[::-1])
        self.assertEqual(len(self.titles()), 6)

    def test_rating_is_only_film_personal_overall_and_never_falls_back(self):
        with Session(self.engine) as session:
            for name in ("Range Alpha", "Range Unknown"):
                session.add(FilmExternalScore(film_id=self.ids[name], source="tmdb", label="TMDB",
                    kind="rating", value=9.0, scale=10.0, fetched_at="2026-10-12T00:00:00Z"))
            session.commit()
        with patch("app.services.viewings.engine", self.engine):
            for name in ("Range Alpha", "Range Unknown"):
                viewing_manager.create(self.ids[name], "2026-10-12", rating=5,
                    idempotency_key="filter-test-" + self.ids[name])
        self.assertEqual(self.titles(rating_min=3, rating_max=3), ["Range Alpha"])
        self.assertEqual(self.titles(rating_min=4), ["Range Beta"])
        self.assertEqual(self.titles(rating_max=3), ["Range Alpha"])
        self.assertEqual(self.titles(rating_min=1, rating_max=5), ["Range Alpha", "Range Beta"])
        self.assertIn("Range Unknown", self.titles())

    def test_effective_manual_year_survives_source_update_and_reads_are_pure(self):
        film_id = self.ids["Range Alpha"]
        with Session(self.engine) as session:
            session.add(FilmMetadataOverride(film_id=film_id, values={"year": 1984}, revision=1))
            session.commit()
        library_manager.upsert_observation({**self.observations[0], "year": 2020})
        with self.engine.connect() as connection:
            before = "\n".join(connection.connection.driver_connection.iterdump())
        self.assertEqual(self.titles(year_min=1984, year_max=1984), ["Range Alpha"])
        self.assertEqual(self.titles(year_min=2020), [])
        with self.engine.connect() as connection:
            self.assertEqual(before, "\n".join(connection.connection.driver_connection.iterdump()))
        with Session(self.engine) as session:
            override = session.get(FilmMetadataOverride, film_id)
            override.values = {"year": None}
            session.add(override)
            session.commit()
        self.assertNotIn("Range Alpha", self.titles(year_min=1870))

    def test_card_only_preserves_order_actions_badges_and_pagination_without_personal_notes(self):
        film_profile_state_manager.upsert(self.ids["Range Alpha"], notes="private note", fields_set={"notes"})
        client = TestClient(app)
        self.addCleanup(client.close)
        url = "/library/films/page?q=Range&rank_exact=true&sort=duration&direction=desc&limit=5"
        original = client.get(url).raise_for_status().json()
        self.assertTrue(any(item["profile_state"].get("notes") for item in original["items"]))
        for suffix in ("", "&offset=500", "&favorite=true", "&year_min=2100"):
            full = client.get(url + suffix).raise_for_status().json()
            cards = client.get(url + suffix + "&card_only=true").raise_for_status().json()
            self.assertEqual({**full, "items": []}, {**cards, "items": []})
            for film, card in zip(full["items"], cards["items"], strict=True):
                for key in ("id", "title", "year", "runtime_minutes", "overview", "countries", "genres",
                            "directors", "micro_genre", "external_scores"):
                    self.assertEqual(card.get(key), film.get(key))
                self.assertNotIn("resolved_sources", card)
                self.assertNotIn("notes", card["profile_state"])
                self.assertEqual(card["profile_state"], {k: v for k, v in film["profile_state"].items() if k != "notes"})
                item = film["primary_item"]
                compact = card["primary_item"]
                self.assertEqual(compact["added_at"], item.get("added_at"))
                for section, fields in (
                    ("artwork", ("backdrop_thumb_local", "backdrop_local", "backdrop_provider")),
                    ("metadata", ("source", "scrape_status", "updated_at")),
                    ("video", ("duration_seconds", "width", "height", "codec", "bitrate", "bit_depth",
                               "dynamic_range", "audio_tracks")),
                ):
                    for key in fields:
                        self.assertEqual((compact.get(section) or {}).get(key), (item.get(section) or {}).get(key))
        self.assertEqual(client.get(url).json(), original)

    def test_api_validation_and_parameter_forwarding(self):
        client = TestClient(app)
        try:
            with patch("app.api.library.library_manager.film_page") as page:
                for query in ("duration_min=0", "duration_max=10001", "duration_min=NaN",
                              "duration_min=1.5", "year_min=1869", "year_max=2101", "favorite=bad",
                              "duration_min=100&duration_max=90", "year_min=2001&year_max=1999",
                              "rating_min=0", "rating_max=6", "rating_min=1.5", "rating_max=NaN",
                              "rating_min=5&rating_max=4", "rank_exact=bad", "card_only=bad"):
                    self.assertEqual(client.get("/library/films/page?" + query).status_code, 422, query)
                page.assert_not_called()
                page.return_value = {"items": [], "total": 0}
                response = client.get("/library/films/page?q=Range&filter=watched&favorite=true"
                    "&duration_min=90&duration_max=120&year_min=1999&year_max=2001&rating_min=3&rating_max=5&sort=added&direction=desc")
                self.assertEqual(response.status_code, 200)
                page.assert_called_once_with(query="Range", filter="watched", favorite=True,
                    duration_min=90, duration_max=120, year_min=1999, year_max=2001,
                    rating_min=3, rating_max=5,
                    sort="added", direction="desc", metadata_status="all", limit=40, offset=0, rank_exact=False)
        finally:
            client.close()

    def test_random_film_respects_filters_exclude_id_and_headers(self):
        film_profile_state_manager.upsert(self.ids["Range Alpha"], notes="private random note", fields_set={"notes"})
        client = TestClient(app)
        self.addCleanup(client.close)

        all_resp = client.get("/library/films/random")
        self.assertEqual(all_resp.status_code, 200)
        self.assertEqual(all_resp.headers.get("cache-control"), "no-store")
        all_body = all_resp.json()
        self.assertEqual(all_body["total"], 6)
        self.assertIn(all_body["item"]["id"], set(self.ids.values()))
        self.assertNotIn("notes", all_body["item"]["profile_state"])

        narrow = client.get(
            "/library/films/random?q=Range&filter=watched&favorite=true"
            "&duration_min=90&duration_max=120&year_min=1999&year_max=2001&rating_min=3&rating_max=4"
        )
        self.assertEqual(narrow.status_code, 200)
        self.assertEqual(narrow.json()["total"], 1)
        self.assertEqual(narrow.json()["item"]["id"], self.ids["Range Alpha"])

        # With 2 favorites, excluding Range Alpha must always select Range Beta while reporting total=2.
        for _ in range(5):
            excluded = client.get(f"/library/films/random?filter=favorite&exclude_id={self.ids['Range Alpha']}")
            self.assertEqual(excluded.status_code, 200)
            self.assertEqual(excluded.json()["total"], 2)
            self.assertEqual(excluded.json()["item"]["id"], self.ids["Range Beta"])

        # With only 1 matching film, excluding it still returns that single matching film.
        singleton = client.get(f"/library/films/random?q=Alpha&exclude_id={self.ids['Range Alpha']}")
        self.assertEqual(singleton.status_code, 200)
        self.assertEqual(singleton.json()["total"], 1)
        self.assertEqual(singleton.json()["item"]["id"], self.ids["Range Alpha"])

        # Empty match set returns total=0 and item=None.
        empty = client.get("/library/films/random?year_min=2100")
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json(), {"total": 0, "item": None})

        # Range inversions fail 422; malformed exclude_id fails 400.
        self.assertEqual(client.get("/library/films/random?year_min=2005&year_max=2000").status_code, 422)
        self.assertEqual(client.get("/library/films/random?rating_min=5&rating_max=2").status_code, 422)
        self.assertEqual(client.get("/library/films/random?exclude_id=bad-id").status_code, 400)

"""Synthetic NFO libraries for the real achievement API, served by e2e/backend.py only."""
from pathlib import Path
from tempfile import mkdtemp

from sqlmodel import Session, select

from app.canonical_models import Film, FilmProfileState, LocalProfile, Viewing
from app.database import engine
from app.services.library import library_manager
from app.services.library_achievements import library_achievements
from app.services.library_sync import library_sync_service
from app.services.projections import projection_coordinator
from app.services.settings import set_media_dirs
from scripts.generate_test_data import _write_artwork


def seed_curated(root: Path, action: str):
    library_manager.clear_all_data()
    library_achievements.preferences({"enabled": False})
    media = Path(mkdtemp(prefix=action, dir=root))
    set_media_dirs([str(media)])
    if action in ("curated_screenings", "curated_full"):
        data = [
            ("The Godfather", 1972, 238), ("The Godfather Part II", 1974, 240),
            ("The Godfather Part III", 1990, 242), ("Before Sunrise", 1995, 76), ("Before Sunset", 2004, 80),
            ("The 400 Blows", 1959, 147), ("Breathless", 1960, 269), ("Cleo", 1962, 499),
            *((f"Nocturne {letter}", 1980 + i, 950000 + i) for i, letter in enumerate("ABCDE")),
        ]
        ratings = {0: 5, 1: 4, 5: 5, 8: 4}
    elif action == "curated_classic":
        data = [("First Light", 1920, 981001), ("Last Clue", 1922, 981002),
                *((f"Past {i}", 1994, None) for i in range(10))]
        ratings = {i: 5 if i < 5 else 3 for i in range(2, 12)}
    elif action == "curated_dna":
        years = [1962] * 8 + [1980] * 8 + [1995] * 4 + [2004] * 8
        names = {1962: "April", 1980: "Harbour", 1995: "Night", 2004: "Tides"}
        data = [(f"{names[year]} {i + 1}", year, 960000 + i)
                for i, year in enumerate(years)]
        ratings = {0: 4, 1: 4, 2: 4, 8: 5, 9: 5, 10: 4, 16: 3, 17: 3, 18: 3, 19: 3}
    else:
        years = [1964, 1971, 1988] + [1994] * 47 + [2003]
        data = [(f"Reel {i + 1}", year, 970000 + i) for i, year in enumerate(years)]
        ratings = dict.fromkeys(range(49))

    def write_movie(i, title, year, tmdb):
        folder = media / title
        folder.mkdir(exist_ok=True)
        (folder / "film.mkv").write_bytes(title.encode() + b"x" * (100 + 20 * i))
        facts = "<genre>Crime</genre><country>HK</country>" if title.startswith("Nocturne") else ""
        if title.startswith("Tides"):
            facts = "<country>CA</country>"
        if action == "curated_classic" and 1 <= i <= 4:
            facts = "<genre>Mystery</genre>"
        identity = f"<tmdbid>{tmdb}</tmdbid>" if tmdb else ""
        (folder / "film.nfo").write_text(
            f"<movie><title>{title}</title><year>{year}</year>{identity}{facts}</movie>",
            encoding="utf-8")
        _write_artwork(folder / "film-poster.jpg", (320, 480), i, year, "Cinema")
        return folder

    for i, movie in enumerate(data):
        write_movie(i, *movie)

    assert library_sync_service.reconcile()["complete"]
    with Session(engine) as session:
        films = {f.canonical_title: f.id for f in session.exec(select(Film))}
        ids = [films[title] for title, _, _ in data]
        profile = session.exec(select(LocalProfile.id).where(LocalProfile.profile_key == "local")).one()
        for i, rating in ratings.items():
            session.add(Viewing(id="view_" + ids[i][5:], profile_id=profile, film_id=ids[i], source="diary",
                                source_record_id=ids[i], watched_at=f"{2008 + i // 6}", watched_at_precision="year"))
            if rating:
                session.add(FilmProfileState(profile_id=profile, film_id=ids[i], rating=rating))
        session.flush()
        projection_coordinator.rebuild_all(session)
        session.commit()
    library_achievements.preferences({"enabled": True})
    library_achievements.reconcile()
    if action == "curated_full":
        # Four themes already active. Run the same scan that completes the trilogy after both spare slots fill.
        for start in (8, 9):
            library_achievements.choose_screening(ids[start:start+3], library_achievements.catalog()["revision"], None)
        folder = write_movie(len(ids), "Before Midnight", 2013, 132344)
        library_sync_service.scan_folder(folder, media_root=str(media))
        library_achievements.reconcile()
    library_achievements.claim()
    return {"ids": ids}

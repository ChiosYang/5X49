"""
NFO File Scanner for tinyMediaManager (TMM) scraped movies.
Parses .nfo XML files to extract rich metadata.
"""
import errno
import hashlib
import os
import re
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.services.artwork_cache import artwork_cache
from app.services.media_roots import MediaBoundaryError, is_link, media_url, safe_path
from app.services.video_probe import video_probe_service
from app.contracts.structured_metadata import (
    CountryObservation,
    CreditObservation,
    GenreObservation,
    ObservationIssue,
    StructuredMetadataObservationDraft,
    TitleObservation,
)


@dataclass(frozen=True)
class FilmObservation:
    film: dict
    structured_metadata: StructuredMetadataObservationDraft | None = None


_EXTRA_VIDEO_FILENAME_RE = re.compile(
    r"(?:^|[ ._-])(sample|trailer|teaser|featurette|behind[ ._-]the[ ._-]scenes)$",
    re.I,
)
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
_SIDECAR_EXTENSIONS = frozenset((".nfo", *_IMAGE_EXTENSIONS))
_UNAMBIGUOUS_EXTRAS_DIRS = frozenset({
    "behind the scenes",
    "bonus features",
    "deleted scenes",
    "extrafanart",
    "extrathumbs",
    "featurette",
    "featurettes",
    "making of",
    "sample",
    "samples",
    "special features",
    "trailer",
    "trailers",
})
_CONTEXT_EXTRAS_DIRS = frozenset({
    "bonus",
    "extra",
    "extras",
    "interviews",
    "other",
    "scenes",
    "shorts",
    "specials",
})


def _normalize_dir_name(name: str) -> str:
    return re.sub(r"[\s._-]+", " ", name.strip()).casefold()


@contextmanager
def _open_safe_scandir(folder: Path, root: Path):
    safe_dir = safe_path(folder, root)
    if is_link(safe_dir):
        raise MediaBoundaryError("Media links are not traversed")
    if (
        os.scandir in os.supports_fd
        and os.open in os.supports_dir_fd
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
    ):
        root_abs = Path(os.path.abspath(root))
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(root_abs, flags)
        try:
            opened = root_abs
            for part in safe_dir.relative_to(root_abs).parts:
                opened = opened / part
                try:
                    next_fd = os.open(part, flags, dir_fd=fd)
                except OSError as exc:
                    exc.filename = str(opened)
                    raise
                os.close(fd)
                fd = next_fd
            with os.scandir(fd) as entries:
                yield entries
        finally:
            os.close(fd)
    else:
        with os.scandir(safe_dir) as entries:
            # Windows lacks fd-based os.scandir; re-verify after opening before yielding entries.
            safe_path(safe_dir, root)
            if is_link(safe_dir):
                raise MediaBoundaryError("Media links are not traversed")
            yield entries


def _is_link_or_absent_error(exc: Exception) -> bool:
    if isinstance(exc, MediaBoundaryError):
        return True
    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        return True
    return isinstance(exc, OSError) and exc.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR)


def _subtree_has_nfo(folder: Path, root: Path) -> bool:
    if is_link(folder):
        return False
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with _open_safe_scandir(current, root) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    entry_path = current / entry.name
                    if is_link(entry_path):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry_path)
                    elif entry_path.suffix.lower() == ".nfo" and entry.is_file(follow_symlinks=False):
                        return True
        except (MediaBoundaryError, OSError) as exc:
            if _is_link_or_absent_error(exc):
                continue
            if isinstance(exc, OSError) and not exc.filename:
                exc.filename = str(current)
            raise
    return False


def _folder_has_movie_content(folder: Path, root: Path) -> bool:
    root_abs = Path(os.path.abspath(root))
    folder_abs = Path(os.path.abspath(folder))
    if folder_abs == root_abs or is_link(folder_abs):
        return False
    try:
        with _open_safe_scandir(folder_abs, root_abs) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                entry_path = folder_abs / entry.name
                if is_link(entry_path) or not entry.is_file(follow_symlinks=False):
                    continue
                suffix = entry_path.suffix.lower()
                if suffix == ".nfo":
                    return True
                if (
                    suffix in NFOScanner.video_extensions
                    and not entry.name.lower().endswith(NFOScanner.ignored_file_suffixes)
                    and not _EXTRA_VIDEO_FILENAME_RE.search(entry_path.stem)
                ):
                    try:
                        if entry.stat(follow_symlinks=False).st_size > 0:
                            return True
                    except FileNotFoundError:
                        continue
    except (MediaBoundaryError, OSError) as exc:
        if _is_link_or_absent_error(exc):
            return False
        raise
    return False


def _has_movie_ancestor(folder: Path, root: Path) -> bool:
    current = folder.parent
    while current != root and current != current.parent:
        if _folder_has_movie_content(current, root):
            return True
        current = current.parent
    return False


def is_extras_directory(
    folder: Path,
    media_dir: Path,
    *,
    ancestor_has_movie: bool | None = None,
) -> bool:
    """Return True when folder is a Plex/Jellyfin/Kodi/TMM extras directory."""
    normalized = _normalize_dir_name(folder.name)
    if normalized not in _UNAMBIGUOUS_EXTRAS_DIRS and normalized not in _CONTEXT_EXTRAS_DIRS:
        return False
    root = Path(os.path.abspath(media_dir))
    try:
        target = safe_path(Path(os.path.abspath(folder)), root)
    except MediaBoundaryError:
        return False
    if target == root or is_link(target):
        return False
    if normalized in _UNAMBIGUOUS_EXTRAS_DIRS:
        return not _subtree_has_nfo(target, root)
    if normalized in _CONTEXT_EXTRAS_DIRS:
        if ancestor_has_movie is None:
            ancestor_has_movie = _has_movie_ancestor(target, root)
        if not ancestor_has_movie:
            return False
        return not _subtree_has_nfo(target, root)
    return False


def is_in_extras_directory(path: Path, media_dir: Path, *, is_directory: bool | None = None) -> bool:
    """Return True when path is an extras directory or nested anywhere inside one."""
    root = Path(os.path.abspath(media_dir))
    try:
        target = safe_path(Path(os.path.abspath(path)), root)
    except MediaBoundaryError:
        return False
    if target == root:
        return False
    rel = target.relative_to(root)
    if is_directory is None:
        is_directory = target.is_dir() if target.exists() else target.suffix == ""
    parts = rel.parts if is_directory else rel.parts[:-1]
    current = root
    ancestor_has_movie = False
    for index, part in enumerate(parts):
        current = current / part
        if is_link(current):
            return False
        if is_extras_directory(current, root, ancestor_has_movie=ancestor_has_movie):
            return True
        # Only a later directory can use this one's movie/collection context.
        if index + 1 < len(parts) and not ancestor_has_movie and _folder_has_movie_content(current, root):
            ancestor_has_movie = True
    return False


class NFOScanner:
    """Scans a directory for TMM-scraped movie folders and parses .nfo files."""

    video_extensions = ['.mp4', '.mkv', '.avi', '.mov', '.wmv', '.m4v', '.ts', '.iso']
    video_probe_fields = (
        "video_width",
        "video_height",
        "video_codec",
        "video_bitrate",
        "video_duration",
        "video_fps",
        "video_dynamic_range",
        "video_bit_depth",
    )
    ignored_file_suffixes = (
        ".part",
        ".tmp",
        ".download",
        ".crdownload",
    )

    def __init__(self, media_dir: str, video_probe_cache: Optional[dict[str, dict]] = None):
        self.media_dir = Path(media_dir).absolute()
        self.errors: list[dict] = []
        self.skipped_links = 0
        self.check_cancelled = lambda: None
        self.video_probe_cache = video_probe_cache or {}

    def scan(self) -> list[dict]:
        """Scan all subdirectories for movies and parse metadata when available."""
        return [item.film for item in self.scan_observed()]

    def scan_observed(self) -> list[FilmObservation]:
        """Scan movies while retaining the internal structured metadata observation."""
        movies = []
        self.errors = []
        self.skipped_links = 0
        pending: list[tuple[Path, bool]] = [(self.media_dir, False)]
        while pending:
            self.check_cancelled()
            folder, ancestor_has_movie = pending.pop()
            try:
                with _open_safe_scandir(folder, self.media_dir) as entries:
                    paths = []
                    children = []
                    for entry in entries:
                        path = folder / entry.name
                        paths.append(path)
                        if not entry.name.startswith("."):
                            children.append((entry.name, path, entry.is_dir(follow_symlinks=False)))
                children.sort(key=lambda item: item[0].casefold())
                # The walk already validated the directory and excluded extras.
                # Reuse its listing, retaining live checks on every selected file.
                movies.extend(self._scan_editions(folder, paths))
                child_ancestor_has_movie = ancestor_has_movie or (
                    folder != self.media_dir and any(is_dir for _, _, is_dir in children)
                    and _folder_has_movie_content(folder, self.media_dir)
                )
                for _name, path, is_dir in reversed(children):
                    if is_link(path):
                        self.skipped_links += 1
                    elif is_dir:
                        try:
                            if is_extras_directory(path, self.media_dir, ancestor_has_movie=child_ancestor_has_movie):
                                continue
                        except (OSError, ValueError, RuntimeError) as exc:
                            failed_path = path
                            raw_filename = getattr(exc, "filename", None)
                            if isinstance(raw_filename, (str, os.PathLike)):
                                candidate = Path(os.path.abspath(raw_filename))
                                if candidate.is_relative_to(self.media_dir):
                                    failed_path = candidate
                            self.errors.append({
                                "directory": str(failed_path.relative_to(self.media_dir)),
                                "code": "permission_denied" if isinstance(exc, PermissionError) else "scan_failed",
                            })
                            continue
                        pending.append((path, child_ancestor_has_movie))
            except (OSError, ValueError, RuntimeError) as exc:
                self.errors.append({"directory": str(folder.relative_to(self.media_dir)),
                                    "code": "permission_denied" if isinstance(exc, PermissionError) else "scan_failed"})
        return movies

    def scan_folder(self, folder: Path | str) -> Optional[dict]:
        """Scan a single movie folder, using NFO when present and filename fallback otherwise."""
        observed = self.scan_folder_observed(folder)
        return observed.film if observed else None

    def scan_folder_editions_observed(self, folder: Path | str, *, video_path: str | None = None) -> list[FilmObservation]:
        folder = safe_path(Path(folder).absolute(), self.media_dir)
        if not folder.is_dir() or is_in_extras_directory(folder, self.media_dir, is_directory=True):
            return []
        return self._scan_editions(folder, list(folder.iterdir()), video_path=video_path)

    def _scan_editions(self, folder: Path, paths: list[Path], *, video_path: str | None = None) -> list[FilmObservation]:
        groups = self._find_video_groups(folder, paths=paths)
        multiple = len(groups) > 1
        sidecars = [path for path in paths if path.suffix.lower() in _SIDECAR_EXTENSIONS]
        if video_path is not None:
            groups = [group for group in groups if str(group[0].resolve()) == video_path]
            if not groups:
                return []
        if not groups:
            observed = self._scan_edition(folder, None, sidecars, multiple=False)
            return [observed] if observed else []
        result = []
        for group in groups:
            observed = self._scan_edition(folder, group[0], sidecars, multiple=multiple)
            if observed:
                observed.film["edition_name"] = group[0].stem if len(groups) > 1 else folder.name
                observed.film["video_parts"] = [str(part.resolve()) for part in group[1:]]
                result.append(observed)
        return result

    def scan_folder_observed(self, folder: Path | str, *, video_file: Path | None = None) -> Optional[FilmObservation]:
        """Scan one folder into Film and structured metadata observations."""
        folder = safe_path(Path(folder).absolute(), self.media_dir)
        if not folder.exists() or not folder.is_dir() or is_in_extras_directory(folder, self.media_dir, is_directory=True):
            return None

        paths = list(folder.iterdir())
        groups = self._find_video_groups(folder, paths=paths)
        video_file = video_file or (groups[0][0] if groups else None)
        sidecars = [p for p in paths if p.suffix.lower() in _SIDECAR_EXTENSIONS]
        return self._scan_edition(folder, video_file, sidecars, multiple=len(groups) > 1)

    def _scan_edition(self, folder: Path, video_file: Path | None, sidecars: list[Path], *,
                      multiple: bool) -> Optional[FilmObservation]:
        nfo_file = self._find_nfo_file(folder, video_file, sidecars=sidecars, multiple=multiple)
        if nfo_file:
            return self._parse_nfo_observed(nfo_file, folder, video_file=video_file, sidecars=sidecars,
                                            multiple=multiple)

        if not video_file:
            return None

        file_title, file_year = self._parse_title_year(video_file.name)

        film_observation = {
            "id": self._build_source_record_id(None, None, file_year, folder, video_file),
            "title": file_title,
            "title_cn": file_title,
            "year": file_year,
            "genres": [],
            "actors": [],
            "folder_name": folder.name,
            "video_file": video_file.name,
            "nfo_source": "filename",
            "metadata_source": "filename",
            "scrape_status": "pending",
            "poster_local": None,
            "backdrop_local": None,
            "poster_path": None,
            "backdrop_path": None,
        }
        film_observation = self._with_file_info(film_observation, folder, video_file)
        return FilmObservation(
            film=film_observation,
            structured_metadata=StructuredMetadataObservationDraft(
                origin_kind="filename",
                source_instance_id="local",
                observed_at=film_observation["metadata_updated_at"],
                complete_fields=frozenset({"titles"}),
                titles=(
                    TitleObservation(file_title, "canonical", "und"),
                    TitleObservation(file_title, "original", "und"),
                ),
            ),
        )

    def parse_nfo(self, nfo_path: Path, folder: Path) -> Optional[dict]:
        """Parse a single .nfo XML file and return standardized movie dict."""
        observed = self._parse_nfo_observed(nfo_path, folder)
        return observed.film if observed else None

    def _parse_nfo_observed(self, nfo_path: Path, folder: Path, *, video_file: Path | None = None,
                            sidecars: list[Path] | None = None, multiple: bool | None = None) -> Optional[FilmObservation]:
        """Parse one NFO into Film and structured metadata observations."""
        try:
            # Parse and fingerprint the exact same bytes in a single NAS read.
            parser = ET.XMLParser()
            digest = hashlib.sha256()
            with nfo_path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(64 * 1024), b""):
                    parser.feed(chunk)
                    digest.update(chunk)
            root = parser.close()
            
            # Extract core fields
            title = root.findtext('originaltitle') or root.findtext('title') or "Unknown"
            title_cn = root.findtext('title') or title
            year = int(root.findtext('year') or 0)
            tmdb_id = root.findtext('tmdbid')
            imdb_id = root.findtext('id')
            # Kodi's typed unique IDs supplement legacy TMM scalar tags. Never
            # infer a provider from an untyped ID or replace an explicit scalar.
            typed_ids = {'tmdb': set(), 'imdb': set()}
            for identity in root.findall('uniqueid'):
                provider = (identity.get('type') or '').casefold()
                value = (identity.text or '').strip()
                if provider == 'tmdb' and value.isascii() and value.isdigit() and int(value) > 0:
                    typed_ids[provider].add(str(int(value)))
                elif provider == 'imdb' and re.fullmatch(r'tt[0-9]+', value):
                    typed_ids[provider].add(value)
            if not tmdb_id and len(typed_ids['tmdb']) == 1:
                tmdb_id = next(iter(typed_ids['tmdb']))
            if not imdb_id and len(typed_ids['imdb']) == 1:
                imdb_id = next(iter(typed_ids['imdb']))
            plot = root.findtext('plot') or root.findtext('outline') or ""
            runtime = int(root.findtext('runtime') or 0)
            
            # Genres (multiple <genre> tags)
            genres = [g.text for g in root.findall('genre') if g.text]
            countries = [c.text for c in root.findall('country') if c.text]
            audio_tracks = self._parse_audio_tracks(root)
            
            # Directors can be flat Kodi elements or nested tinyMediaManager elements.
            director_observations = self._director_observations(root)
            director = director_observations[0].name if director_observations else ""
            
            # Ratings
            imdb_rating = None
            for rating in root.findall('.//rating'):
                if rating.get('name') == 'imdb':
                    val = rating.findtext('value')
                    if val:
                        imdb_rating = float(val)
                        break
            
            # Actors (top 5)
            structured_actors, actor_issues = self._actor_observations(root)
            actors = [
                {"name": actor.name, "role": actor.character}
                for actor in structured_actors[:5]
            ]
            
            # Image paths (local files)
            folder_name = folder.name
            if sidecars is None:
                with _open_safe_scandir(folder.absolute(), self.media_dir) as entries:
                    sidecars = [folder / entry.name for entry in entries]
            images = [path for path in sidecars if path.suffix.lower() in _IMAGE_EXTENSIONS]
            poster_local = self._find_image(folder, "-poster", video_file, images, multiple=multiple)
            fanart_local = self._find_image(folder, "-fanart", video_file, images, multiple=multiple)
            poster_thumb_local = artwork_cache.generate(folder / poster_local, "poster") if poster_local else None
            backdrop_thumb_local = artwork_cache.generate(folder / fanart_local, "backdrop") if fanart_local else None
            
            # Also get TMDB URLs as fallback
            poster_url = None
            for thumb in root.findall('thumb'):
                if thumb.get('aspect') == 'poster' and thumb.text:
                    poster_url = thumb.text
                    break
            
            fanart_url = None
            fanart_elem = root.find('fanart/thumb')
            if fanart_elem is not None and fanart_elem.text:
                fanart_url = fanart_elem.text
            
            if video_file is None and multiple is None:
                video_file = self._find_video_file(folder)
            source_record_id = self._build_source_record_id(tmdb_id, imdb_id, year, folder, video_file)
            generator = root.findtext('generator') or ""
            nfo_source = "tmdb" if generator.strip().lower() == "5x49" else "tmm"
            
            film_observation = {
                "id": source_record_id,
                "title": title,
                "title_cn": title_cn,
                "year": year,
                "tmdb_id": tmdb_id,
                "imdb_id": imdb_id,
                "plot": plot,
                "runtime": runtime,
                "countries": countries,
                "audio_tracks": audio_tracks,
                "genres": genres,
                "director": director,
                "imdb_rating": imdb_rating,
                "actors": actors,
                # Local paths (relative to media mount point)
                "poster_local": media_url(folder / poster_local, self.media_dir) if poster_local else None,
                "backdrop_local": media_url(folder / fanart_local, self.media_dir) if fanart_local else None,
                "poster_thumb_local": poster_thumb_local,
                "backdrop_thumb_local": backdrop_thumb_local,
                # TMDB CDN fallbacks
                "poster_path": self._extract_tmdb_path(poster_url),
                "backdrop_path": self._extract_tmdb_path(fanart_url),
                # Folder info
                "folder_name": folder_name,
                "video_file": video_file.name if video_file else None,
                "nfo_source": nfo_source,
                "metadata_source": nfo_source,
                "scrape_status": "matched",
                **self.nfo_signature(nfo_path, fingerprint=digest.hexdigest()),
            }
            film_observation = self._with_file_info(film_observation, folder, video_file)
            title_value = (root.findtext("title") or title).strip()
            original_value = (root.findtext("originaltitle") or title).strip()
            title_locale = self._title_locale(root.findtext("language"))
            original_locale = self._title_locale(root.findtext("originallanguage"))
            titles = [
                TitleObservation(title_value, "canonical", title_locale),
                TitleObservation(original_value, "original", original_locale),
            ]
            if title_value != original_value:
                titles.append(TitleObservation(title_value, "localized", title_locale))
            genre_observations = []
            for element in root.findall("genre"):
                value = (element.text or "").strip()
                if not value:
                    continue
                raw_id = element.get("tmdbid") or element.get("tmdb_id")
                tmdb_genre_id = int(raw_id) if raw_id and raw_id.isdigit() else None
                genre_observations.append(
                    GenreObservation(value=value, tmdb_id=tmdb_genre_id, locale="und")
                )
            observation = StructuredMetadataObservationDraft(
                origin_kind="nfo",
                source_instance_id="local",
                observed_at=film_observation["metadata_updated_at"],
                titles=tuple(titles),
                countries=tuple(CountryObservation(value) for value in countries),
                credits=tuple((*director_observations, *structured_actors)),
                genres=tuple(genre_observations),
                issues=tuple(actor_issues),
            )
            return FilmObservation(film=film_observation, structured_metadata=observation)

        except ET.ParseError as e:
            self.errors.append({"directory": str(folder.relative_to(self.media_dir)), "code": "invalid_nfo"})
            print(f"  NFO XML parse error: {e}")
            return None
        except Exception as e:
            self.errors.append({"directory": str(folder.relative_to(self.media_dir)), "code": "scan_failed"})
            print(f"  NFO parse error: {type(e).__name__}")
            return None

    def _director_observations(self, root: ET.Element) -> list[CreditObservation]:
        directors: list[CreditObservation] = []
        for index, element in enumerate(root.findall("director")):
            name = (element.findtext("name") or element.text or "").strip()
            if not name:
                continue
            external_id = element.get("tmdbid") or element.findtext("tmdbid")
            directors.append(
                CreditObservation(
                    name=name,
                    department="Directing",
                    job="Director",
                    billing_order=index,
                    provider="tmdb.person" if external_id else None,
                    external_id=external_id.strip() if external_id else None,
                )
            )
        return directors

    def _actor_observations(
        self,
        root: ET.Element,
    ) -> tuple[list[CreditObservation], list[ObservationIssue]]:
        actors: list[CreditObservation] = []
        issues: list[ObservationIssue] = []
        for index, element in enumerate(root.findall("actor")):
            name = (element.findtext("name") or "").strip()
            if not name:
                issues.append(
                    ObservationIssue(
                        "credit",
                        "credit_invalid",
                        {"index": index, "has_name": False},
                    )
                )
                continue
            role = (element.findtext("role") or "").strip()
            raw_order = (element.findtext("order") or "").strip()
            billing_order = int(raw_order) if raw_order.isdigit() else index
            external_id = element.get("tmdbid") or element.findtext("tmdbid")
            actors.append(
                CreditObservation(
                    name=name,
                    department="Acting",
                    job="Actor",
                    character=role,
                    billing_order=billing_order,
                    provider="tmdb.person" if external_id else None,
                    external_id=external_id.strip() if external_id else None,
                )
            )
        return actors, issues

    @staticmethod
    def _title_locale(value: Optional[str]) -> str:
        if not value or not value.strip():
            return "und"
        normalized = value.strip().replace("_", "-")
        if normalized.casefold() in {"zh", "zh-cn", "zh-hans"}:
            return "zh-CN"
        return normalized

    def _safe_file(self, path: Path) -> bool:
        try:
            safe_path(path, self.media_dir)
            return path.is_file()
        except ValueError:
            return False
        except OSError:
            self.errors.append({"directory": str(path.parent.relative_to(self.media_dir)), "code": "scan_failed"})
            return False

    def _find_image(self, folder: Path, suffix: str, video_file: Optional[Path], images: list[Path], *,
                    multiple: bool | None = None) -> Optional[str]:
        """Find an image file with the given suffix (-poster, -fanart, etc.)."""
        if not images:
            return None
        names = {path.name.casefold() for path in images}
        if video_file:
            for ext in _IMAGE_EXTENSIONS:
                preferred = folder / f"{video_file.stem}{suffix}{ext}"
                if preferred.name.casefold() in names and self._safe_file(preferred):
                    return preferred.name
        candidates = [path for path in images if path.stem.lower().endswith(suffix)]
        if candidates and multiple is None:
            multiple = len(self._find_video_groups(folder)) > 1
        if candidates and not multiple:
            for ext in _IMAGE_EXTENSIONS:
                matches = sorted((p for p in candidates if p.match(f"*{suffix}{ext}")), key=lambda p: p.name.lower())
                matches = [p for p in matches if self._safe_file(p)]
                if matches:
                    return matches[0].name

        fallback_names = {
            "-poster": ["poster"],
            "-fanart": ["fanart", "thumb"],
        }.get(suffix, [])
        for name in fallback_names:
            for ext in _IMAGE_EXTENSIONS:
                image_path = folder / f"{name}{ext}"
                if image_path.name.casefold() in names and self._safe_file(image_path):
                    return image_path.name

        return None

    def _find_nfo_file(self, folder: Path, video_file: Optional[Path], *,
                       sidecars: list[Path] | None = None, multiple: bool | None = None) -> Optional[Path]:
        paths = sidecars if sidecars is not None else folder.iterdir()
        nfo_files = sorted(
            (
                p for p in paths
                if not p.name.startswith(".") and p.suffix.lower() == ".nfo" and self._safe_file(p)
            ),
            key=lambda path: (path.name.casefold(), path.name),
        )
        if video_file:
            exact_name = f"{video_file.stem}.nfo"
            for candidate in nfo_files:
                if candidate.name == exact_name:
                    return candidate
            exact_stem_matches = [candidate for candidate in nfo_files if candidate.stem == video_file.stem]
            if len(exact_stem_matches) == 1:
                return exact_stem_matches[0]
            if len(exact_stem_matches) > 1:
                return None
            preferred_folded = exact_name.casefold()
            folded_matches = [candidate for candidate in nfo_files if candidate.name.casefold() == preferred_folded]
            if len(folded_matches) == 1:
                return folded_matches[0]
            if len(folded_matches) > 1:
                return None

        for candidate in nfo_files:
            if candidate.name == "movie.nfo":
                return candidate
        movie_nfo_matches = [candidate for candidate in nfo_files if candidate.name.casefold() == "movie.nfo"]
        if len(movie_nfo_matches) == 1:
            return movie_nfo_matches[0]
        if len(movie_nfo_matches) > 1:
            return None

        # Never apply another video's per-file NFO to an unrelated edition.
        if nfo_files and multiple is None:
            multiple = len(self._find_video_groups(folder)) > 1
        return nfo_files[0] if nfo_files and not multiple else None

    def nfo_signature(self, nfo_path: Path, *, fingerprint: str | None = None) -> dict:
        stat = nfo_path.stat()
        return {
            "nfo_file": nfo_path.name,
            "nfo_path": str(nfo_path.resolve()),
            "nfo_size": stat.st_size,
            "nfo_mtime": stat.st_mtime,
            "nfo_fingerprint": fingerprint or self._file_sha256(nfo_path),
        }

    def _file_sha256(self, path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _parse_audio_tracks(self, root: ET.Element) -> list[dict]:
        """Extract compact audio stream metadata from TMM/Kodi-style NFO."""
        tracks = []
        for audio in root.findall('.//streamdetails/audio'):
            codec = audio.findtext('codec') or ""
            language = audio.findtext('language') or ""
            channels = audio.findtext('channels') or ""
            if codec or language or channels:
                tracks.append({
                    "codec": codec,
                    "language": language,
                    "channels": channels,
                })
        return tracks

    def _build_source_record_id(
        self,
        tmdb_id: Optional[str],
        imdb_id: Optional[str],
        year: int,
        folder: Path,
        video_file: Optional[Path],
    ) -> str:
        """Build a stable ASCII ID suitable for URL path segments."""
        tmdb_part = self._sanitize_id_part(tmdb_id)
        if tmdb_part:
            return f"{tmdb_part}_{year}" if year else tmdb_part

        imdb_part = self._sanitize_id_part(imdb_id)
        if imdb_part:
            return f"{imdb_part}_{year}" if year else imdb_part

        source_path = video_file.resolve() if video_file else folder.resolve()
        digest = hashlib.sha256(str(source_path).encode("utf-8")).hexdigest()[:16]
        return f"local_{digest}"

    def _sanitize_id_part(self, value: Optional[str]) -> Optional[str]:
        if not value:
            return None

        cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "", value.strip())
        return cleaned or None

    def _find_video_groups(self, folder: Path, *, paths: list[Path] | None = None) -> list[list[Path]]:
        entries = paths if paths is not None else folder.iterdir()
        videos = sorted((path for path in entries
            if not path.name.startswith(".") and path.suffix.lower() in self.video_extensions and self._is_usable_video_file(path)
            and not _EXTRA_VIDEO_FILENAME_RE.search(path.stem)), key=lambda path: path.name.casefold())
        split = re.compile(r"^(.*?)[ ._-](cd|disc|disk|part)[ ._-]?([1-9][0-9]*)(.*)$", re.I)
        candidates = {}
        singles = []
        for video in videos:
            match = split.match(video.stem)
            if match:
                key = (match[1].casefold(), match[2].lower(), match[4].casefold(), video.suffix.lower())
                candidates.setdefault(key, []).append((int(match[3]), video))
            else:
                singles.append([video])
        for entries in candidates.values():
            entries.sort()
            numbers = [number for number, _ in entries]
            # Only a contiguous sequence starting at 1 is an unambiguous split.
            # Separate per-file NFOs can describe different films; preserve them.
            separate_nfos = [path.with_suffix(".nfo") for _, path in entries]
            if len(entries) > 1 and numbers == list(range(1, len(entries) + 1)) and not all(p.exists() for p in separate_nfos):
                singles.append([path for _, path in entries])
            else:
                singles.extend([path] for _, path in entries)
        return sorted(singles, key=lambda group: group[0].name.casefold())

    def _find_video_file(self, folder: Path) -> Optional[Path]:
        groups = self._find_video_groups(folder)
        return groups[0][0] if groups else None

    def _is_usable_video_file(self, path: Path) -> bool:
        lower_name = path.name.lower()
        if lower_name.endswith(self.ignored_file_suffixes):
            return False
        try:
            return self._safe_file(path) and path.stat().st_size > 0
        except OSError:
            self.errors.append({"directory": str(path.parent.relative_to(self.media_dir)), "code": "scan_failed"})
            return False

    def _with_file_info(self, film_observation: dict, folder: Path, video_file: Optional[Path]) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        resolved = video_file.resolve() if video_file else None
        film_observation.update({
            "folder_name": folder.name,
            "folder_path": str(resolved.parent if resolved and resolved.parent == folder else folder.resolve()),
            "last_seen_at": now,
            "missing_since": None,
            "library_status": "available",
            "metadata_updated_at": now,
        })

        if video_file:
            stat = video_file.stat()
            media_path = str(resolved)
            film_observation.update({
                "media_path": media_path,
                "video_file": video_file.name,
                "file_size": stat.st_size,
                "file_mtime": stat.st_mtime,
            })
            probe_data = self._cached_video_probe(media_path, stat.st_size, stat.st_mtime)
            if not probe_data:
                probe_data = video_probe_service.probe(video_file)
            if probe_data:
                if film_observation.get("audio_tracks"):
                    probe_data.pop("audio_tracks", None)
                film_observation.update(probe_data)

        return film_observation

    def _cached_video_probe(self, media_path: str, file_size: int, file_mtime: float) -> dict:
        cached = self.video_probe_cache.get(media_path)
        if not cached:
            return {}
        if cached.get("file_size") != file_size or cached.get("file_mtime") != file_mtime:
            return {}

        probe_data = {
            field: cached.get(field)
            for field in self.video_probe_fields
            if cached.get(field) is not None
        }
        if cached.get("audio_tracks"):
            probe_data["audio_tracks"] = cached["audio_tracks"]
        return probe_data

    def _parse_title_year(self, name: str) -> tuple[str, int]:
        """Extract a usable title and year from a folder or filename."""
        import re

        stem = Path(name).stem
        match = re.search(r"(19\d{2}|20\d{2})", stem)
        year = int(match.group(1)) if match else 0
        title_part = stem[:match.start()] if match else stem
        title = re.sub(r"[\._\-\[\]\(\)]+", " ", title_part).strip()
        title = re.sub(r"\s+", " ", title) or stem
        return title, year

    def _extract_tmdb_path(self, url: Optional[str]) -> Optional[str]:
        """Extract TMDB path from full URL for use with image.tmdb.org prefix."""
        if not url:
            return None
        # URL format: https://image.tmdb.org/t/p/original/xxx.jpg
        # We want to extract: /xxx.jpg
        if "image.tmdb.org" in url:
            parts = url.split("/original")
            if len(parts) > 1:
                return parts[1]
        return None


# Test scanner if run directly
if __name__ == "__main__":
    import json
    test_dir = "/Users/alicolia/Projects/movies-nfo-test"
    scanner = NFOScanner(test_dir)
    movies = scanner.scan()
    print(json.dumps(movies[:2], indent=2, ensure_ascii=False))

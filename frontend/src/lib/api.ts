const API_BASE_URL = "/api";
const HALL = `${API_BASE_URL}/profile/v2/achievements`;

const segment = (value: string) => encodeURIComponent(value);
const preEncodedSegment = (value: string) => {
  try {
    const decoded = decodeURIComponent(value);
    if (decoded === "." || decoded === "..") return encodeURIComponent(value);
    return encodeURIComponent(decoded);
  } catch {
    return encodeURIComponent(value);
  }
};
const mediaPath = (path: string) => {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  const encode = normalized.startsWith("/media/_roots/") ? preEncodedSegment : segment;
  return normalized.split("/").map(encode).join("/");
};

export const API = {
  videoHealth: () => `${API_BASE_URL}/maintenance/video-health`,
  videoHealthConfig: () => `${API_BASE_URL}/maintenance/video-health/config`,
  videoHealthQueue: () => `${API_BASE_URL}/maintenance/video-health/queue`,
  videoHealthCancel: () => `${API_BASE_URL}/maintenance/video-health/cancel`,
  videoHealthFiles: (status = "abnormal", offset = 0) => `${API_BASE_URL}/maintenance/video-health/files?${new URLSearchParams({ status, offset: String(offset), limit: "20" })}`,
  videoHealthFile: (id: string) => `${API_BASE_URL}/maintenance/video-health/files/${segment(id)}`,
  settingsMediaDirs: () => `${API_BASE_URL}/settings/media-dirs`,
  backups: () => `${API_BASE_URL}/maintenance/backups`,
  backup: (id: string) => `${API_BASE_URL}/maintenance/backups/${segment(id)}`,
  portableExport: () => `${API_BASE_URL}/maintenance/exports/portable`,
  diaryCsvExport: () => `${API_BASE_URL}/maintenance/exports/diary.csv`,
  diagnostics: () => `${API_BASE_URL}/diagnostics`,
  providerDiagnostics: () => `${API_BASE_URL}/diagnostics/providers`,
  askStatus: () => `${API_BASE_URL}/ask/status`,
  askInterpret: () => `${API_BASE_URL}/ask/interpret`,
  askResolve: () => `${API_BASE_URL}/ask/resolve`,
  askQuery: () => `${API_BASE_URL}/ask/query`,
  cinemaDna: () => `${API_BASE_URL}/profile/cinema-dna`,
  achievements: () => HALL,
  achievement: (id: string) => `${id.startsWith("lib_") ? HALL : API_BASE_URL + "/profile/achievements"}/${segment(id)}`,
  achievementFilms: (id: string, kind: "earned" | "next", limit: number, offset: number, country: string,
    preview: boolean, personal = false, decade = "") =>
    `${id.startsWith("lib_") || (personal && kind === "next") ? HALL : API_BASE_URL + "/profile/achievements"}/${segment(id)}/films?kind=${kind}&limit=${limit}&offset=${offset}`
    + (country ? `&country=${segment(country)}` : "") + (preview ? "&preview=true" : "")
    + (decade ? `&decade=${segment(decade)}` : ""),
  achievementPreferences: () => `${HALL}/preferences`,
  achievementVisibility: (id: string) => `${HALL}/${segment(id)}/visibility`,
  achievementMilestone: (id: string) => `${HALL}/${segment(id)}/milestone`,
  screenings: (offset?: number) => `${HALL}/screenings` + (offset === undefined ? "" : `?limit=3&offset=${offset}`),
  screeningFilms: (q: string, offset: number) =>
    `${HALL}/screenings/films?${new URLSearchParams({ q, offset: String(offset), limit: "6" })}`,
  libraryDirectors: (offset: number) => `${HALL}/directors?limit=6&offset=${offset}`,
  libraryDirector: (id: string) => `${HALL}/directors/${segment(id)}`,
  achievementSuggestions: (offset: number) => `${HALL}/suggestions?limit=6&offset=${offset}`,
  adoptAchievement: (id: string) => `${HALL}/suggestions/${segment(id)}/adopt`,
  achievementClaims: (includeHistory: boolean) =>
    `${HALL}/notifications/claim?include_history=${includeHistory}`,
  achievementPaths: () => `${API_BASE_URL}/profile/achievement-paths`,
  achievementDirectors: (q: string, offset: number) =>
    `${API_BASE_URL}/profile/achievement-directors?${new URLSearchParams({ q, offset: String(offset) })}`,
  achievementDirector: (id: string) => `${API_BASE_URL}/profile/achievement-directors/${segment(id)}`,
  cinemaDnaFacets: (dimension: string, metric: string, offset = 0) =>
    `${API_BASE_URL}/profile/cinema-dna/facets/${segment(dimension)}?${new URLSearchParams({ metric, offset: String(offset), limit: "20" })}`,
  cinemaDnaContributors: (dimension: string, key: string, metric: string, offset = 0) =>
    `${API_BASE_URL}/profile/cinema-dna/contributors?${new URLSearchParams({ dimension, key, metric, offset: String(offset), limit: "40" })}`,
  baseUrl: API_BASE_URL,

  workflows: () => `${API_BASE_URL}/workflows`,
  workflow: (id: string) => `${API_BASE_URL}/workflows/${segment(id)}`,
  workflowCancel: (id: string) => `${API_BASE_URL}/workflows/${segment(id)}/cancel`,
  workflowRetry: (id: string) => `${API_BASE_URL}/workflows/${segment(id)}/retry`,

  mediaUrl: (path: string) => `${API_BASE_URL}${mediaPath(path)}`,
  providerArtworkUrl: (path: string) => path.startsWith("http://") || path.startsWith("https://")
    ? path
    : `https://image.tmdb.org/t/p/original${path.startsWith("/") ? path : `/${path}`}`,
  metadataSearch: () => `${API_BASE_URL}/metadata/search`,
  metadataMovie: (tmdbId: number) => `${API_BASE_URL}/metadata/movie/${tmdbId}`,

  libraryFilms: () => `${API_BASE_URL}/library/films`,
  identityReviews: (offset = 0) => `${API_BASE_URL}/library/identity-reviews?limit=40&offset=${offset}`,
  identityReview: (id: string) => `${API_BASE_URL}/library/identity-reviews/${segment(id)}`,
  identityPreview: (id: string) => `${API_BASE_URL}/library/identity-reviews/${segment(id)}/preview`,
  identityConfirm: (id: string) => `${API_BASE_URL}/library/identity-reviews/${segment(id)}/confirm`,
  libraryFilmPage: (params = new URLSearchParams()) => `${API_BASE_URL}/library/films/page${params.size ? `?${params}` : ""}`,
  libraryFilmRandom: (params = new URLSearchParams()) => `${API_BASE_URL}/library/films/random${params.size ? `?${params}` : ""}`,
  exploreOverview: () => `${API_BASE_URL}/explore`,
  exploreContext: (params: URLSearchParams) => `${API_BASE_URL}/explore/context?${params}`,
  exploreFacets: (dimension: string, params: { q?: string; limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.q) query.set("q", params.q);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset !== undefined) query.set("offset", String(params.offset));
    return `${API_BASE_URL}/explore/facets/${segment(dimension)}${query.size ? `?${query}` : ""}`;
  },
  exploreFilms: (params: URLSearchParams) => `${API_BASE_URL}/explore/films${params.size ? `?${params}` : ""}`,
  libraryFilm: (filmId: string) => `${API_BASE_URL}/library/films/${segment(filmId)}`,
  filmProfileState: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/profile-state`,
  filmMetadata: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/metadata`,
  filmAnalysis: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/analysis`,
  filmAnalysisReview: (filmId: string, offset = 0) => `${API_BASE_URL}/films/${segment(filmId)}/analysis-review?offset=${offset}`,
  filmAnalysisTranslation: (filmId: string, locale: string, offset: number) =>
    `${API_BASE_URL}/films/${segment(filmId)}/analysis-translation/${segment(locale)}?offset=${offset}`,
  filmAnalysisTargets: (filmId: string, predicate: string, query: string, entityType?: string) => `${API_BASE_URL}/films/${segment(filmId)}/analysis-review/targets?${new URLSearchParams({ predicate, q: query, ...(entityType ? { entity_type: entityType } : {}) })}`,
  assertionReview: (filmId: string, assertionId: string) => `${API_BASE_URL}/films/${segment(filmId)}/assertions/${segment(assertionId)}/review`,
  assertionVisibility: (filmId: string, assertionId: string) => `${API_BASE_URL}/films/${segment(filmId)}/assertions/${segment(assertionId)}/visibility`,
  analysisResolution: (filmId: string, reviewId: string) => `${API_BASE_URL}/films/${segment(filmId)}/analysis-reviews/${segment(reviewId)}`,
  filmGraph: (filmId: string, options?: { includeGenealogy?: boolean }) =>
    `${API_BASE_URL}/films/${segment(filmId)}/graph${options?.includeGenealogy ? "?include_genealogy=true" : ""}`,
  filmAnalysisRuns: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/analysis-runs`,
  filmArtwork: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/artwork`,
  filmExternalScores: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/external-scores/refresh`,
  filmScrape: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/scrape`,
  filmScrapeCandidates: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/scrape/candidates`,
  filmScrapeConfirm: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/scrape/confirm`,
  libraryItemRefresh: (itemId: string) => `${API_BASE_URL}/library/items/${segment(itemId)}/refresh`,
  libraryItemIgnore: (itemId: string) => `${API_BASE_URL}/library/items/${segment(itemId)}/ignore`,
  filmPrimaryEdition: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/primary-edition`,
  profileViewings: (params: {
    limit?: number;
    offset?: number;
    filmId?: string;
    view?: "timeline" | "recent";
    q?: string;
    year?: number | null;
    minRating?: number | null;
    hasNotes?: boolean;
    rewatchOnly?: boolean;
  } = {}) => {
    const query = new URLSearchParams();
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset !== undefined) query.set("offset", String(params.offset));
    if (params.filmId) query.set("film_id", params.filmId);
    if (params.view) query.set("view", params.view);
    if (params.q && params.q.trim()) query.set("q", params.q.trim());
    if (params.year) query.set("year", String(params.year));
    if (params.minRating) query.set("min_rating", String(params.minRating));
    if (params.hasNotes) query.set("has_notes", "true");
    if (params.rewatchOnly) query.set("rewatch_only", "true");
    return `${API_BASE_URL}/profile/viewings${query.size ? `?${query}` : ""}`;
  },
  filmViewings: (filmId: string) => `${API_BASE_URL}/films/${segment(filmId)}/viewings`,
  viewing: (viewingId: string) => `${API_BASE_URL}/viewings/${segment(viewingId)}`,
  activityEvents: (params: {
    aggregate_type?: string;
    aggregate_id?: string;
    type?: string;
    command_id?: string;
    correlation_id?: string;
    limit?: number;
  } = {}) => {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
    });
    return `${API_BASE_URL}/activity/events${query.size ? `?${query}` : ""}`;
  },
  operationPreview: (snapshotId: string) => `${API_BASE_URL}/operations/${segment(snapshotId)}/preview`,
  operationRestore: (snapshotId: string) => `${API_BASE_URL}/operations/${segment(snapshotId)}/restore`,

  libraryExternalScoresBatch: () => `${API_BASE_URL}/library/external-scores/refresh`,
  libraryExternalScoresStatus: () => `${API_BASE_URL}/library/external-scores/status`,
  libraryScrapeBatch: () => `${API_BASE_URL}/library/scrape`,
  libraryScrapeStatus: () => `${API_BASE_URL}/library/scrape/status`,
  libraryOrganizeRoot: () => `${API_BASE_URL}/library/organize-root`,
  libraryOrganizationCandidates: () => `${API_BASE_URL}/library/organization/candidates`,
  libraryOrganizationPreview: () => `${API_BASE_URL}/library/organization/preview`,
  libraryOrganizationConfirm: () => `${API_BASE_URL}/library/organization/confirm`,
  libraryOrganizeStatus: () => `${API_BASE_URL}/library/organize/status`,
  libraryRootVideos: () => `${API_BASE_URL}/library/root-videos`,
  libraryScan: () => `${API_BASE_URL}/library/scan`,
  libraryReconcile: () => `${API_BASE_URL}/library/reconcile`,
  libraryCleanupMissing: () => `${API_BASE_URL}/library/missing`,
  librarySyncStatus: () => `${API_BASE_URL}/library/sync/status`,
  librarySeed: () => `${API_BASE_URL}/library/seed`,
  libraryClear: () => `${API_BASE_URL}/library/data`,

  settingsModel: () => `${API_BASE_URL}/settings/model`,
  settingsBaseUrl: () => `${API_BASE_URL}/settings/base-url`,
  settingsMediaDir: () => `${API_BASE_URL}/settings/media-dir`,
  settingsLanguage: () => `${API_BASE_URL}/settings/language`,
  settingsArtworkLanguage: () => `${API_BASE_URL}/settings/artwork-language`,
  settingsLibraryWatch: () => `${API_BASE_URL}/settings/library-watch`,
  settingsAutoOrganizeRoot: () => `${API_BASE_URL}/settings/auto-organize-root`,
  settingsScrapeConfirmation: () => `${API_BASE_URL}/settings/scrape-confirmation`,
  settingsTmdb: () => `${API_BASE_URL}/settings/tmdb`,
  settingsTmdbTest: () => `${API_BASE_URL}/settings/tmdb/test`,
  settingsTestApiKey: () => `${API_BASE_URL}/settings/test-api-key`,
  settingsModelsRefresh: () => `${API_BASE_URL}/settings/models/refresh`,
  systemListDirs: () => `${API_BASE_URL}/sys/list-dirs`,
};

export default API;

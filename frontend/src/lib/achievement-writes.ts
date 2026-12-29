import { mutate } from "swr";
import { API } from "./api";
import { pathEvidence } from "./achievements";
import type { Paths } from "./global-graph";

export const ACHIEVEMENT_UPDATE = "5x49:achievement-change";
export const DISMISS_AWARDS = "5x49:dismiss-awards";
export const HISTORY_MESSAGE = "5x49:historical-awards";

function isAchievementKey(key: unknown) {
  return typeof key === "string" && (key.startsWith("/api/profile/achievement") || key.startsWith(API.achievements()));
}

export function refreshAchievements() {
  return mutate(isAchievementKey);
}

export function dismissAwards() {
  window.dispatchEvent(new Event(DISMISS_AWARDS));
  void mutate(HISTORY_MESSAGE, [], { revalidate: false });
}

export function achievementLibraryEvent(event: Event) {
  let reason: string;
  let filmId: string;
  try {
    const payload = JSON.parse((event as MessageEvent<string>).data);
    reason = payload.reason;
    filmId = payload.film_id;
  } catch { return; }
  if (reason === "data_clear") {
    dismissAwards();
    void mutate(isAchievementKey, undefined, { revalidate: true });
  }
  if (reason === "analysis_review_updated") {
    void mutate(API.achievement("A11"), undefined, { revalidate: true });
    void mutate(API.achievement("A19"), undefined, { revalidate: true });
    void mutate(API.achievements(), undefined, { revalidate: true });
  }
  if (["viewing_created", "viewing_updated", "viewing_deleted", "profile_state_updated"].includes(reason)) {
    if (/^film_[a-f0-9]{32}$/.test(filmId)) void mutate(API.filmViewings(filmId));
  }
}

// Unlock checks are independent of the successful viewing write and its retry receipt.
export function notifyAchievements(includeHistory = false) {
  window.dispatchEvent(new CustomEvent(ACHIEVEMENT_UPDATE, { detail: { includeHistory } }));
}

export async function saveAchievement(url: string, body: object, method = "PUT") {
  const response = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!response.ok) throw new Error("Achievement update failed");
}

export async function recordAchievementPath(result: Paths) {
  const evidence = pathEvidence(result);
  if (!evidence) return;
  await saveAchievement(API.achievementPaths(), evidence, "POST");
  notifyAchievements();
}

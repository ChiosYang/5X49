"use client";

import useSWR from "swr";
import { API } from "@/lib/api";

type Translation = {
  status: "missing" | "pending" | "ready" | "original" | "unavailable" | "failed";
  run_id: string | null;
  locale: string;
  fields: Record<string, { original: string; text: string }>;
  titles: Record<string, string>;
};

async function read(url: string, method: "GET" | "POST"): Promise<Translation> {
  const response = await fetch(url, { method, cache: "no-store" });
  if (!response.ok) throw new Error("Translation unavailable");
  return response.json();
}

export function useAnalysisTranslation(filmId: string, runId: string | null, locale: string, offset: number, enabled: boolean) {
  const url = API.filmAnalysisTranslation(filmId, locale, offset);
  const { data, error, mutate } = useSWR<Translation>(enabled ? [url, runId] : null, async () => {
    const view = await read(url, "GET");
    return view.run_id === runId && view.status === "missing" ? read(url, "POST") : view;
  }, {
    refreshInterval: view => view?.status === "pending" ? 1800 : 0,
    shouldRetryOnError: false,
  });
  const current = data?.run_id === runId && data.locale === locale ? data : undefined;
  return {
    data: current,
    failed: Boolean(error) || current?.status === "failed" || current?.status === "unavailable",
    refresh: () => mutate(),
    retry: () => mutate(read(url + "&retry=true", "POST"), { revalidate: false }),
  };
}

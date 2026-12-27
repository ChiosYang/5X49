"use client";

import { useClientMount } from "@/hooks/useClientMount";
import { shouldRefreshLibraryEvent } from "@/lib/library-interactions";
import { subscribeLibraryEvents } from "@/lib/library-events";
import { useLocale } from "next-intl";
import { useRouter } from "next/navigation";
import { useEffect, useRef } from "react";

export default function LibraryEventsRefresher() {
  const router = useRouter();
  const locale = useLocale();
  const clientMount = useClientMount();
  const firstHydration = useRef(!clientMount);
  const refreshTimer = useRef<number | null>(null);

  useEffect(() => {
    const scheduleRefresh = () => {
      if (refreshTimer.current) {
        window.clearTimeout(refreshTimer.current);
      }

      refreshTimer.current = window.setTimeout(() => {
        // A late prefetch from the previous locale can overwrite this cookie.
        // Match next-intl's session cookie and keep refresh on the rendered locale.
        document.cookie = `NEXT_LOCALE=${encodeURIComponent(locale)}; Path=/; SameSite=Lax`;
        router.refresh();
      }, 750);
    };

    const handleLibraryChange = (event: Event) => {
      try {
        const data = JSON.parse((event as MessageEvent<string>).data);
        if (shouldRefreshLibraryEvent(data.reason)) scheduleRefresh();
      } catch { /* Ignore malformed invalidations. */ }
    };

    const unsubscribe = subscribeLibraryEvents([["library_changed", handleLibraryChange]], ({ revision }) => {
      // The router can restore old HTML on Back. With watching off, a file
      // added outside the application would not advance the SSE revision.
      const snapshot = firstHydration.current && /\/library\/?$/.test(location.pathname)
        ? document.querySelector("main[data-library-revision]")?.getAttribute("data-library-revision")
        : undefined;
      firstHydration.current = false;
      if (!revision || revision !== snapshot) scheduleRefresh();
    });

    return () => {
      firstHydration.current = false;
      if (refreshTimer.current) {
        window.clearTimeout(refreshTimer.current);
      }
      unsubscribe();
    };
  }, [router, locale]);

  return null;
}

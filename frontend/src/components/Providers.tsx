"use client";

import { SWRConfig } from "swr";
import { fetcher } from "@/lib/fetcher";
import FilmReturnRestoration from "./FilmReturnRestoration";
import AchievementNotices from "./achievements/AchievementNotices";
import { TechnicalModeProvider } from "./TechnicalModeProvider";

export default function Providers({ children }: { children: React.ReactNode }) {
  return (
    <SWRConfig
      value={{
        fetcher,
        revalidateOnFocus: false,
        dedupingInterval: 5000,
        errorRetryCount: 1,
      }}
    >
      <TechnicalModeProvider>
        <FilmReturnRestoration />
        <AchievementNotices />
        {children}
      </TechnicalModeProvider>
    </SWRConfig>
  );
}

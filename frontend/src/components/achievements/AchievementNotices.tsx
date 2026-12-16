"use client";

import { useCallback, useEffect, useState } from "react";
import { X } from "lucide-react";
import { useTranslations } from "next-intl";
import useSWR, { mutate } from "swr";
import { Link } from "@/i18n/routing";
import { API } from "@/lib/api";
import { hallHref, type Catalog } from "@/lib/achievements";
import { ACHIEVEMENT_UPDATE, DISMISS_AWARDS, HISTORY_MESSAGE, refreshAchievements } from "@/lib/achievement-writes";
import { BadgeArt } from "./BadgeArt";
import { useBadgeText } from "./badgeText";
import styles from "./achievements.module.css";

type Claims = { history: string[]; unlocked: string[] };

export default function AchievementNotices() {
  const t = useTranslations("Achievements");
  const describe = useBadgeText();
  const [notice, setNotice] = useState<string[]>([]);
  const { data: catalog } = useSWR<Catalog>(notice.length ? API.achievements() : null, { dedupingInterval: 0 });
  const [retry, setRetry] = useState<"gallery" | "live" | null>(null);
  const claim = useCallback(async (includeHistory: boolean) => {
    try {
      const response = await fetch(API.achievementClaims(includeHistory), { method: "POST" });
      if (!response.ok) throw new Error();
      const result: Claims = await response.json();
      setRetry(null);
      if (result.history.length) void mutate(HISTORY_MESSAGE, result.history, { revalidate: false });
      if (result.unlocked.length) setNotice(result.unlocked);
    } catch {
      // Retrying this read/claim never resubmits the user's viewing.
      setRetry(includeHistory ? "gallery" : "live");
    }
  }, []);
  const close = useCallback(() => { setNotice([]); setRetry(null); }, []);

  useEffect(() => {
    const handle = (event: Event) => {
      const includeHistory = (event as CustomEvent).detail?.includeHistory === true;
      if (!includeHistory) void refreshAchievements();
      void claim(includeHistory);
    };
    window.addEventListener(ACHIEVEMENT_UPDATE, handle);
    window.addEventListener(DISMISS_AWARDS, close);
    return () => {
      window.removeEventListener(ACHIEVEMENT_UPDATE, handle);
      window.removeEventListener(DISMISS_AWARDS, close);
    };
  }, [claim, close]);

  useEffect(() => {
    if (!notice.length) return;
    const timer = window.setTimeout(close, 10000);
    return () => window.clearTimeout(timer);
  }, [notice, close]);

  const ids = catalog?.notifications ? notice.filter(id => catalog.items.some(item => item.id === id && item.unlocked)) : [];
  if (!ids.length && !retry) return null;
  const single = ids.length === 1;
  const first = catalog?.items.find(item => item.id === ids[0]);
  return (
    <aside role="status" aria-live="polite" className={styles.notice}>
      {first && <BadgeArt badge={first} />}
      <div>
        {ids.length > 0 && <Link className="focus-ring" onClick={close} href={hallHref(single ? { badge: ids[0] } : { shelf: "memories" })}>
          <strong>{single && first ? t("unlockedOne", { name: describe(first).name }) :
            t("unlockedMany", { count: ids.length })}</strong>
          <span>{single && ids[0] !== "A11" ? t("fullCollection") : t("memories")} ↗</span>
        </Link>}
        {retry && <button className="focus-ring" onClick={() => void claim(retry === "gallery")}>{t("claimError")}</button>}
      </div>
      <button aria-label={t("dismiss")} className="focus-ring self-start p-3" onClick={close}><X size={18} /></button>
    </aside>
  );
}

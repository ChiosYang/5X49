import Image from "next/image";
import { useTranslations } from "next-intl";
import { LockKeyhole } from "lucide-react";
import type { Badge } from "@/lib/achievements";
import styles from "./achievements.module.css";

export function BadgeArt({ id, hidden = false }: { id: string; hidden?: boolean }) {
  return (
    <span className={styles.pin} aria-hidden="true">
      {hidden ? <LockKeyhole strokeWidth={1.25} /> :
        <Image src={`/achievements/${id}.webp`} width={360} height={360} unoptimized alt="" />}
    </span>
  );
}

export function Rarity({ badge }: { badge: Badge }) {
  const t = useTranslations("Achievements");
  return badge.rarity ? <span className={styles.gem} data-tier={badge.rarity}>{t(`rarity.${badge.rarity}`)}</span> : null;
}

export function Progress({ badge }: { badge: Badge }) {
  const t = useTranslations("Achievements");
  if (badge.count === undefined || !badge.goal) return null;
  return (
    <span className={styles.progress}>
      <progress aria-label={t("progress")} max={badge.goal} value={Math.min(badge.goal, badge.count)} />
      <span><b>{badge.count}</b> / {badge.goal}</span>
    </span>
  );
}

import Image from "next/image";
import { useTranslations } from "next-intl";
import { LockKeyhole } from "lucide-react";
import type { Badge } from "@/lib/achievements";
import { LibraryPin } from "./LibraryPin";
import styles from "./achievements.module.css";

export function BadgeArt({ badge }: { badge: Badge }) {
  const { id, hidden, kind } = badge;
  return (
    <span className={styles.pin} aria-hidden="true">
      {hidden ? <LockKeyhole strokeWidth={1.25} /> : kind ?
        <LibraryPin kind={kind} variant={badge.variant} label={badge.label} /> :
        /^A(0[1-9]|1[0-2])$/.test(id) && <Image src={`/achievements/${id}.webp`} width={360} height={360} unoptimized alt="" />}
    </span>
  );
}

export function Rarity({ badge }: { badge: Badge }) {
  const t = useTranslations("Achievements");
  if (badge.kind) return <span className={styles.hint}>{t(`groups.${badge.group}`)}</span>;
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

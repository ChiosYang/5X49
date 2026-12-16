import { useLocale, useTranslations } from "next-intl";
import { isScreening, type Badge, type Suggestion, type Taste } from "@/lib/achievements";
import { formatExploreFacetLabel } from "@/lib/explore";

const zhGenres = new Map(Object.entries({
  Action: "动作", Adventure: "冒险", Animation: "动画", Comedy: "喜剧", Crime: "犯罪",
  Documentary: "纪录", Drama: "剧情", Family: "家庭", Fantasy: "奇幻", History: "历史",
  Horror: "恐怖", Music: "音乐", Mystery: "悬疑", Romance: "爱情", "Science Fiction": "科幻",
  "TV Movie": "电视", Thriller: "惊悚", War: "战争", Western: "西部",
}));
const goalNames = new Map([[3, "三"], [5, "五"], [8, "八"], [10, "十"], [20, "二十"]]);

const comboGenres = new Map(Object.entries({
  "80": "Crime", "37": "Western", "16": "Animation", "53": "Thriller", "878": "Science Fiction",
}));

function genreName(label: string, locale: string) {
  return locale === "zh" ? zhGenres.get(label) ?? label : label;
}

export function useTasteText() {
  const t = useTranslations("Achievements.curated");
  const locale = useLocale();
  return ({ dimension, label, rated_count, average }: Taste) => {
    const name = dimension === "director" ? t("director", { name: label }) :
      dimension === "genre" ? genreName(label, locale) : formatExploreFacetLabel(dimension, label, label, locale);
    return t("average", { label: name, count: rated_count, stars: average.toFixed(1) });
  };
}

// Only known classic IDs are translation keys. Local metadata is always plain text.
export function useBadgeText() {
  const t = useTranslations("Achievements");
  const locale = useLocale();
  return (badge: Badge | Suggestion) => {
    const { kind, goal = 0, label = "" } = badge;
    if (!kind) {
      if ("hidden" in badge && badge.hidden) return {
        name: t("secret"), rule: t("lockedHint"), art: t("secretHint"), title: t("secret"),
      };
      const name = t(`pins.${badge.id}.name`);
      return { name, title: name, rule: t(`pins.${badge.id}.rule`), art: t(`pins.${badge.id}.art`) };
    }
    if (kind === "eras") {
      const rule = t("libraryPins.ruleEras", { goal });
      return { name: t("libraryPins.eras"), title: t("libraryPins.titleEras"), art: rule, rule };
    }
    if (kind === "signature") {
      const name = t("curated.signature");
      const rule = t("curated.signatureRule", { goal, eras: badge.era_goal ?? 5 });
      return { name, title: name, rule, art: rule };
    }
    if (isScreening(kind) || kind === "combo") {
      const name = badge.name?.[locale === "zh" ? "zh" : "en"] ?? label;
      if (kind !== "combo") {
        const rule = t(`curated.${kind}Rule`, { goal });
        return { name, title: name, rule, art: rule };
      }
      const code = badge.country ?? "";
      const region = /^[A-Z]{2}$/.test(code) ? formatExploreFacetLabel("country", code, code, locale) : code;
      const genre = genreName(comboGenres.get(badge.genre?.split(":")[1] ?? "") ?? "", locale);
      const rule = badge.decade
        ? t("curated.comboDecade", { region, goal, decade: formatExploreFacetLabel("decade", String(badge.decade), "", locale) })
        : t("curated.comboRule", { region, goal, genre });
      return { name, title: name, rule, art: rule };
    }
    const mystery = kind === "genre" && label === "Mystery";
    const topic = (kind === "country" && /^[A-Z]{2}$/.test(label)) || kind === "decade"
      ? formatExploreFacetLabel(kind, label, label, locale)
      : kind === "genre" && locale === "zh" ? zhGenres.get(label) ?? label : label;
    const suffix = ({ country: "Country", genre: "Genre", director: "Director", decade: "Decade" } as const)[kind];
    const values = { label: topic, goal, number: goalNames.get(goal) ?? String(goal) };
    const name = mystery ? t("libraryPins.mystery") : t(`libraryPins.name${suffix}`, values);
    const title = mystery ? t("libraryPins.titleMystery") : t(`libraryPins.title${suffix}`, values);
    const rule = t(`libraryPins.rule${suffix}`, values);
    return { name, title, rule, art: rule };
  };
}

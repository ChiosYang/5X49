import { useLocale, useTranslations } from "next-intl";
import { isScreening, type Badge, type Suggestion, type Taste } from "@/lib/achievements";
import { formatExploreFacetLabel } from "@/lib/explore";

const zhGenres = new Map(Object.entries({
  Action: "动作", Adventure: "冒险", Animation: "动画", Comedy: "喜剧", Crime: "犯罪",
  Documentary: "纪录", Drama: "剧情", Family: "家庭", Fantasy: "奇幻", History: "历史",
  Horror: "恐怖", Music: "音乐", Mystery: "悬疑", Romance: "爱情", "Science Fiction": "科幻",
  "TV Movie": "电视", Thriller: "惊悚", War: "战争", Western: "西部",
}));
const goalNames = new Map([[3, "三"], [5, "五"], [8, "八"], [10, "十"], [20, "二十"], [30, "三十"], [50, "五十"]]);

const comboGenres = new Map(Object.entries({
  "16": "Animation", "18": "Drama", "27": "Horror", "37": "Western",
  "53": "Thriller", "80": "Crime", "878": "Science Fiction",
}));

type CuratedCopy = { zh: [string, string]; en: [string, string] };

// Offline editorial names & titles for common genres, decades, and film countries.
// Mystery keeps its dedicated V2.0 translation keys.
const curatedGenres = new Map<string, CuratedCopy>(Object.entries({
  Action: { zh: ["肾上腺素片场", "动作片场常客"], en: ["Stunt Reel", "Action regular"] },
  Adventure: { zh: ["远方地平线", "银幕探险家"], en: ["Beyond the Map", "Screen explorer"] },
  Animation: { zh: ["赛璐珞梦境", "手绘造梦师"], en: ["Cel Dreams", "Animation dreamer"] },
  Comedy: { zh: ["哄堂大笑", "喜剧头排客"], en: ["Front Row Laughs", "Comedy regular"] },
  Crime: { zh: ["暗巷回声", "黑色影迷"], en: ["Midnight Alley", "Noir watcher"] },
  Documentary: { zh: ["真实之眼", "纪实观察者"], en: ["Eye of Truth", "Documentary witness"] },
  Drama: { zh: ["人间百态", "剧情片守望者"], en: ["Human Portraits", "Drama devotee"] },
  Family: { zh: ["客厅放映夜", "合家欢放映员"], en: ["Living Room Matinee", "Matinee host"] },
  Fantasy: { zh: ["异世界门票", "奇幻漫游者"], en: ["Otherworld Ticket", "Fantasy wanderer"] },
  History: { zh: ["银幕编年史", "影史漫步者"], en: ["Screen Chronicle", "History chronicler"] },
  Horror: { zh: ["午夜惊魂场", "午夜场常客"], en: ["Midnight Screening", "Midnight regular"] },
  Music: { zh: ["银幕留声机", "声画漫游者"], en: ["Silver Gramophone", "Soundtrack listener"] },
  Romance: { zh: ["暗涌情书", "银幕浪漫派"], en: ["Celluloid Letters", "Screen romantic"] },
  "Science Fiction": { zh: ["星海漫游", "星际放映员"], en: ["Starfield Drift", "Sci-fi voyager"] },
  "TV Movie": { zh: ["小银幕夜话", "荧光屏夜游者"], en: ["Late-Night Broadcast", "Small-screen owl"] },
  Thriller: { zh: ["屏息时刻", "悬念追光者"], en: ["Edge of the Seat", "Suspense seeker"] },
  War: { zh: ["烽火胶片", "历史见证者"], en: ["Frontline Reels", "War chronicle viewer"] },
  Western: { zh: ["落日荒原", "西部独行客"], en: ["Sunset Frontier", "Frontier rider"] },
}));

const curatedDecades = new Map<string, CuratedCopy>(Object.entries({
  "1920": { zh: ["无声霓虹", "默片守夜人"], en: ["Silent Neon", "Silent-era keeper"] },
  "1930": { zh: ["有声初啼", "黄金初声客"], en: ["First Talkies", "Early sound witness"] },
  "1940": { zh: ["暗影与柔光", "黑白片鉴赏家"], en: ["Shadows & Soft Light", "Noir-era witness"] },
  "1950": { zh: ["银幕黄金年代", "黄金年代影迷"], en: ["Silver Screen Gold", "Fifties cinephile"] },
  "1960": { zh: ["新浪潮纪元", "六十年代旅人"], en: ["New Wave Decade", "Sixties traveller"] },
  "1970": { zh: ["胶片叛逆期", "七十年代放映员"], en: ["Celluloid Rebels", "Seventies projectionist"] },
  "1980": { zh: ["录像带之夜", "八十年代夜行者"], en: ["VHS Midnight", "Eighties night owl"] },
  "1990": { zh: ["千禧前夜", "九十年代守望者"], en: ["Eve of 2000", "Nineties witness"] },
  "2000": { zh: ["新世纪胶片", "千禧银幕旅人"], en: ["Turn of the Century", "2000s cinephile"] },
  "2010": { zh: ["数字光影志", "一零年代观察家"], en: ["Digital Cinema Log", "2010s observer"] },
  "2020": { zh: ["当下银幕", "当代影迷"], en: ["Present Tense", "Contemporary viewer"] },
}));

const curatedCountries = new Map<string, CuratedCopy>(Object.entries({
  US: { zh: ["星光大道来信", "美国电影旅人"], en: ["Letter from Hollywood", "US cinema traveller"] },
  GB: { zh: ["雾都放映厅", "英伦银幕客"], en: ["Fog & Celluloid", "British cinema guest"] },
  IT: { zh: ["罗马午后场", "亚平宁影迷"], en: ["Afternoon in Rome", "Italian cinema guest"] },
  DE: { zh: ["柏林暗房", "德语电影旅人"], en: ["Berlin Darkroom", "German cinema traveller"] },
  KR: { zh: ["汉江夜色", "韩国电影旅人"], en: ["Seoul After Dark", "Korean cinema traveller"] },
  HK: { zh: ["霓虹与雨夜", "港片守夜人"], en: ["Neon & Rain", "Hong Kong night owl"] },
  TW: { zh: ["南国风铃", "台湾电影旅人"], en: ["Island Wind Chimes", "Taiwanese cinema guest"] },
  CN: { zh: ["山河光影志", "华语银幕行者"], en: ["Rivers & Celluloid", "Chinese cinema traveller"] },
  SE: { zh: ["仲夏与冬光", "瑞典电影旅人"], en: ["Midsummer & Winter Light", "Swedish cinema guest"] },
  RU: { zh: ["雪原长镜头", "俄语电影旅人"], en: ["Long Takes in Snow", "Russian cinema traveller"] },
  ES: { zh: ["马德里午夜", "西班牙电影旅人"], en: ["Madrid Midnight", "Spanish cinema guest"] },
  IR: { zh: ["橄榄树与公路", "伊朗电影旅人"], en: ["Olive Trees & Roads", "Iranian cinema traveller"] },
  IN: { zh: ["季风放映室", "印度电影旅人"], en: ["Monsoon Matinee", "Indian cinema traveller"] },
  CA: { zh: ["北境银幕", "加拿大电影旅人"], en: ["Northern Screen", "Canadian cinema guest"] },
  AU: { zh: ["南十字荒野", "澳洲电影旅人"], en: ["Southern Cross Reels", "Australian cinema guest"] },
  MX: { zh: ["烈日与尘土", "墨西哥电影旅人"], en: ["Sun & Dust", "Mexican cinema guest"] },
  BR: { zh: ["热带放映厅", "巴西电影旅人"], en: ["Tropical Cinema", "Brazilian cinema guest"] },
  PL: { zh: ["华沙灰调", "波兰电影旅人"], en: ["Warsaw Studies", "Polish cinema guest"] },
  DK: { zh: ["哥本哈根微光", "丹麦电影旅人"], en: ["Copenhagen Light", "Danish cinema guest"] },
  CZ: { zh: ["布拉格之春", "捷克电影旅人"], en: ["Prague Reels", "Czech cinema guest"] },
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
  const lang = locale === "zh" ? "zh" : "en";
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
      const name = badge.name?.[lang] ?? label;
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
    const editorial = kind === "genre" ? curatedGenres.get(label) :
      kind === "decade" ? curatedDecades.get(label) :
      kind === "country" ? curatedCountries.get(label) : undefined;
    const name = mystery ? t("libraryPins.mystery") : editorial ? editorial[lang][0] : t(`libraryPins.name${suffix}`, values);
    const title = mystery ? t("libraryPins.titleMystery") : editorial ? editorial[lang][1] : t(`libraryPins.title${suffix}`, values);
    const rule = t(`libraryPins.rule${suffix}`, values);
    return { name, title, rule, art: rule };
  };
}

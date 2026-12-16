"""Small, offline, source-checked sets. See docs/features/curated-achievements-v21.md.

Keys identify a particular scope. Do not reuse a key for an expanded series.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Member:
    zh: str
    en: str
    year: int | None
    tmdb: int | None = None
    imdb: str | None = None
    film_id: str | None = None


@dataclass(frozen=True)
class Roster:
    key: str
    zh: str
    en: str
    version: int
    source: str
    source_url: str
    members: tuple[Member, ...]
    reviewed_on: str = "2026-12-16"


ROSTERS = {entry.key: entry for entry in (
    Roster("series/godfather", "教父三部曲", "The Godfather Trilogy", 1,
           "Paramount Pictures", "https://www.paramountmovies.com/collections/the-godfather-trilogy", (
        Member("教父", "The Godfather", 1972, 238, "tt0068646"),
        Member("教父2", "The Godfather Part II", 1974, 240, "tt0071562"),
        Member("教父3", "The Godfather Part III", 1990, 242, "tt0099674"),
    )),
    Roster("series/infernal", "无间道三部曲", "Infernal Affairs Trilogy", 1,
           "Criterion", "https://www.criterion.com/boxsets/6276-the-infernal-affairs-trilogy", (
        Member("无间道", "Infernal Affairs", 2002, 10775, "tt0338564"),
        Member("无间道Ⅱ", "Infernal Affairs II", 2003, 11647, "tt0369060"),
        Member("无间道Ⅲ：终极无间", "Infernal Affairs III", 2003, 14310, "tt0374339"),
    )),
    Roster("series/rings", "指环王三部曲", "The Lord of the Rings Trilogy", 1,
           "Fathom Entertainment", "https://www.fathomentertainment.com/series/the-lord-of-the-rings-trilogy/", (
        Member("指环王1：护戒使者", "The Lord of the Rings: The Fellowship of the Ring", 2001, 120, "tt0120737"),
        Member("指环王2：双塔奇兵", "The Lord of the Rings: The Two Towers", 2002, 121, "tt0167261"),
        Member("指环王3：王者无敌", "The Lord of the Rings: The Return of the King", 2003, 122, "tt0167260"),
    )),
    Roster("series/future", "回到未来三部曲", "Back to the Future Trilogy", 1,
           "Universal Pictures", "https://www.universalpicturesathome.com/movies/back-to-the-future-trilogy", (
        Member("回到未来", "Back to the Future", 1985, 105, "tt0088763"),
        Member("回到未来2", "Back to the Future Part II", 1989, 165, "tt0096874"),
        Member("回到未来3", "Back to the Future Part III", 1990, 196, "tt0099088"),
    )),
    Roster("series/before", "爱在三部曲", "The Before Trilogy", 1,
           "Criterion", "https://www.criterion.com/boxsets/1237-the-before-trilogy", (
        Member("爱在黎明破晓前", "Before Sunrise", 1995, 76, "tt0112471"),
        Member("爱在日落黄昏时", "Before Sunset", 2004, 80, "tt0381681"),
        Member("爱在午夜降临前", "Before Midnight", 2013, 132344, "tt2209418"),
    )),
    Roster("series/colors", "蓝白红三部曲", "Three Colors Trilogy", 1,
           "Criterion", "https://www.criterion.com/boxsets/844-three-colors", (
        Member("蓝白红三部曲之蓝", "Three Colours: Blue", 1993, 108, "tt0108394"),
        Member("蓝白红三部曲之白", "Three Colours: White", 1994, 109, "tt0111507"),
        Member("蓝白红三部曲之红", "Three Colours: Red", 1994, 110, "tt0111495"),
    )),
    Roster("showcase/wave", "法国新浪潮 · 三种目光", "French New Wave · Three Voices", 1,
           "Criterion", "https://www.criterion.com/shop/collection/4-french-new-wave/list", (
        Member("四百击", "The 400 Blows", 1959, 147, "tt0053198"),
        Member("精疲力尽", "Breathless", 1960, 269, "tt0053472"),
        Member("五至七时的克莱奥", "Cléo from 5 to 7", 1962, 499, "tt0055852"),
    )),
)}

@dataclass(frozen=True)
class Combination:
    zh: str
    en: str
    country: str
    genre: str | None = None
    decade: int | None = None


# A source-checked showcase and a factual intersection have distinct scopes.
COMBINATIONS = {
    "combo/hk-crime": Combination("香港犯罪片", "Hong Kong crime films", "HK", "tmdb.movie.genre:80"),
    "combo/it-western": Combination("意大利西部片", "Italian westerns", "IT", "tmdb.movie.genre:37"),
    "combo/jp-animation": Combination("日本动画片", "Japanese animation", "JP", "tmdb.movie.genre:16"),
    "combo/kr-thriller": Combination("韩国惊悚片", "Korean thrillers", "KR", "tmdb.movie.genre:53"),
    "combo/us-scifi": Combination("美国科幻片", "US science fiction", "US", "tmdb.movie.genre:878"),
    "combo/fr-sixties": Combination("法国 · 1960 年代", "France · 1960s", "FR", decade=1960),
}

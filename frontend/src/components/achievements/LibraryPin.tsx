import { useId } from "react";
import type { LibraryKind } from "@/lib/achievements";

// The same five enamel dies are used from the tiny diary title to the zoomed atlas.
const palettes = {
  director: [["#bc5346", "#661922"], ["#509990", "#113e45"]],
  country: [["#37a88e", "#0a454c"], ["#4892b5", "#164264"]],
  genre: [["#a366a9", "#452554"], ["#d0564f", "#681c35"]],
  decade: [["#e28b43", "#8b3625"], ["#649bbb", "#15465e"]],
  eras: [["#488baf", "#233361"], ["#b2749f", "#552f67"]],
};

const flare = "M0 -9 Q1 -2 8 0 Q1 1 0 9 Q-1 1 -8 0 Q-1 -2 0 -9Z";
const film = "M27 133C13 106 121 100 132 70C143 36 43 57 31 29";

export function LibraryPin({ kind, variant = 0, label }: { kind: LibraryKind; variant?: number; label?: string }) {
  const prefix = useId().replaceAll(":", "");
  const paint = (name: string) => `url(#${prefix}-${name})`;
  const [light, dark] = palettes[kind][variant % 2];
  const rim = paint("rim"), enamel = paint("color"), face = paint("night"), pearl = paint("pearl");
  const outline = { stroke: rim, strokeWidth: 4, strokeLinejoin: "round" as const };
  return (
    <svg viewBox="0 0 160 160" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" data-pin={kind}>
      <defs>
        <linearGradient id={prefix + "-rim"} x1="7%" x2="68%" y1="0%" y2="100%">
          {["#8b5235", "#fff7d5", "#d7ae78", "#76422b", "#fff2c2", "#bd8452", "#f8d8a5", "#805538"]
            .map((color, i) => <stop key={i} offset={i / 7} stopColor={color} />)}
        </linearGradient>
        <linearGradient id={prefix + "-color"} x1=".15" x2=".67" y2="1">
          <stop stopColor="#fff5d7"/><stop offset=".16" stopColor={light}/><stop offset=".64" stopColor={dark}/>
          <stop offset="1" stopColor={light}/>
        </linearGradient>
        <linearGradient id={prefix + "-night"} x2=".5" y2="1">
          <stop stopColor="#566674"/><stop offset=".54" stopColor="#0d1725"/><stop offset="1" stopColor="#253446"/>
        </linearGradient>
        <linearGradient id={prefix + "-pearl"} x2=".85" y2="1">
          <stop stopColor="#fffcef"/><stop offset=".5" stopColor="#e6c9a0"/><stop offset="1" stopColor="#fff1cf"/>
        </linearGradient>
        <radialGradient id={prefix + "-lens"} cx=".33" cy=".24" r=".8">
          <stop stopColor="#d8fffb"/><stop offset=".23" stopColor={light}/><stop offset=".57" stopColor={dark}/>
          <stop offset=".89" stopColor="#090e1f"/><stop offset="1" stopColor={light}/>
        </radialGradient>
      </defs>
      {kind === "director" && <g transform="rotate(-7 80 80)">
        <path d="M16 65H145V131Q145 143 133 143H28Q16 143 16 131Z" fill={enamel} {...outline}/>
        <rect x="23" y="87" width="115" height="47" rx="4" fill={face} stroke={rim} strokeWidth="2"/>
        <path d="M33 102H62M33 112H54M33 122H62M99 105H127M104 117H127" stroke={rim} strokeWidth="2"/>
        <g transform="rotate(-15 22 60)">
          <rect x="15" y="39" width="130" height="21" rx="4" fill={face} {...outline}/>
          {[22,52,82,112].map(x => <path key={x} transform={`translate(${x} 42)`} d="M0 0H15L25 15H10Z" fill={pearl}/>)}
        </g>
        <rect x="16" y="62" width="129" height="20" rx="3" fill={face} {...outline}/>
        {[22,52,82,112].map(x => <path key={x} transform={`translate(${x} 65)`} d="M10 0H25L15 14H0Z" fill={pearl}/>)}
        <path d="M14 79V47L27 44L45 79Z" fill={enamel} stroke={rim} strokeWidth="3"/>
        <circle cx="24" cy="55" r="4" fill={rim}/><circle cx="24" cy="71" r="3" fill={rim}/>
        <circle cx="80" cy="111" r="30" fill={enamel} {...outline}/>
        <circle cx="80" cy="111" r="22" fill={face} stroke={rim} strokeWidth="2"/>
        {Array.from({ length: 6 }, (_, i) => <path key={i} d="M60 106L83 100L95 106"
          transform={`rotate(${60*i} 80 111)`} stroke={rim} strokeWidth="1.5"/>)}
        <circle cx="80" cy="111" r="11" fill={paint("lens")}/><path d={flare} transform="translate(75 105) scale(.55)" fill={pearl}/>
      </g>}
      {kind === "country" && <g transform="rotate(-6 80 80)">
        <path d="M13 51L56 35L99 53L144 37V122L100 139L56 119L13 136Z" fill={enamel} {...outline}/>
        <path d="M56 35V119L100 139V53Z" fill={face} stroke={rim} strokeWidth="2.5"/>
        <path d="M18 111L39 80L54 97L73 72L100 113L121 72L141 88V119L100 135L56 115L18 129Z" fill={face} stroke={rim} strokeWidth="1.8"/>
        <path d="M26 121C44 87 44 128 80 106S112 120 131 104" stroke={pearl} strokeWidth="2.5" strokeDasharray="4 4"/>
        <path d="M78 103C66 87 43 65 43 48A35 35 0 1 1 113 48C113 67 92 85 78 103Z" fill={enamel} {...outline}/>
        <circle cx="78" cy="48" r="25" fill={face} stroke={rim} strokeWidth="2.5"/>
        <g transform="rotate(24 78 48)" stroke={rim} strokeWidth="1.4">
          <path d="M78 24L85 43L99 48L84 53L78 72L72 53L57 48L72 43Z" fill={pearl}/>
          <path d="M78 24V48L85 43ZM78 72V48L72 53ZM57 48H78L72 43ZM99 48H78L84 53Z" fill={dark}/>
        </g>
        <circle cx="78" cy="48" r="4" fill={rim}/><path d={flare} transform="translate(129 62)" fill={pearl}/>
      </g>}
      {kind === "genre" && <g transform="rotate(-21 80 80)">
        <path d="M12 38H148V66A14 14 0 0 0 148 94V122H12V94A14 14 0 0 0 12 66Z" fill={enamel} {...outline}/>
        <path d="M19 46H140V61Q114 80 140 99V115H19V99Q45 80 19 61Z" stroke={rim} strokeWidth="2.5" fill={face}/>
        <path d="M113 41V119" stroke={pearl} strokeWidth="2" strokeDasharray="4 5"/>
        <path d="M33 56H105M33 104H105" stroke={rim} strokeWidth="2.5"/>
        <path d={flare} transform="translate(40 80)" fill={pearl}/><path d={flare} transform="translate(101 80)" fill={pearl}/>
        <g transform="rotate(13 71 80)">
          <path d="M71 23L96 44L94 117L71 136L48 117L46 44Z" fill={enamel} {...outline}/>
          <path d="M71 33L89 48V111L71 126L53 111V48Z" stroke={pearl} strokeWidth="1.6"/>
          <path d="M64 81C47 64 65 51 75 55C87 58 91 71 78 81L84 105H58Z" fill={face} stroke={rim} strokeWidth="3"/>
          <circle cx="71" cy="45" r="3" fill={rim}/><circle cx="71" cy="115" r="3" fill={rim}/>
        </g>
      </g>}
      {kind === "decade" && <g transform="rotate(-10 80 80)">
        <rect x="24" y="29" width="117" height="105" rx="14" fill={face} {...outline}/>
        <rect x="19" y="23" width="116" height="105" rx="12" fill={enamel} {...outline}/>
        <rect x="28" y="32" width="98" height="59" rx="6" fill={face} stroke={rim} strokeWidth="2"/>
        {[55,99].map(cx => <g key={cx}>
          <circle cx={cx} cy="59" r="20" fill={rim}/>
          {Array.from({length: 5}, (_, i) => <circle key={i} cx={cx} cy="47" r="5.5" fill={face} transform={`rotate(${72*i} ${cx} 59)`}/>)}
          <circle cx={cx} cy="59" r="4.5" fill={dark} stroke={pearl} strokeWidth="1.2"/>
        </g>)}
        <path d="M38 67Q42 85 50 85H105Q111 85 116 68" fill="none" stroke={pearl} strokeWidth="2.4"/>
        <path d="M34 127L42 97H112L120 127Z" fill={face} stroke={rim} strokeWidth="3"/>
        <text x="77" y="119" textAnchor="middle" fontSize="22" fontWeight="700" fontFamily="Georgia,serif" fill={pearl}>{label?.slice(-2)}s</text>
        <circle cx="29" cy="115" r="3" fill={rim}/><circle cx="124" cy="115" r="3" fill={rim}/>
      </g>}
      {kind === "eras" && <g transform="rotate(-9 80 80)">
        <path d="M42 124L133 93L126 128L49 147Z" fill={face} {...outline}/>
        <path d="M36 29L118 12L133 36L37 66Z" fill={face} {...outline}/>
        <path d={film} stroke={rim} strokeWidth="42"/>
        <path d={film} stroke={face} strokeWidth="36"/>
        <path d={film} stroke={pearl} strokeWidth="31" strokeDasharray="4 5"/>
        <path d={film} stroke={face} strokeWidth="24"/>
        <path d={film} stroke={enamel} strokeWidth="20" strokeDasharray="29 4"/>
        <path d={flare} transform="translate(79 79) scale(2.65)" fill={pearl} stroke={rim} strokeWidth=".8"/>
        <path d={flare} transform="translate(38 73)" fill={pearl}/><path d={flare} transform="translate(119 111)" fill={pearl}/>
      </g>}
    </svg>
  );
}

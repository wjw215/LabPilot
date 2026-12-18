// The same folded receipt and flight path mark both entry points.
export function Flight(){
 return <svg className="flight" viewBox="0 0 340 142" aria-hidden="true">
  <defs>
   <linearGradient id="wing" x1="0" x2=".9" y1=".7" y2="0">
    <stop stopColor="#3262fa"/><stop offset=".52" stopColor="#6866ff"/><stop offset="1" stopColor="#a97bff"/>
   </linearGradient>
   <linearGradient id="fold" x2="1" y2="1">
    <stop stopColor="#92e3ff"/><stop offset="1" stopColor="#6752ff"/>
   </linearGradient>
   <linearGradient id="paper" x2="1" y2=".85">
    <stop stopColor="white"/><stop offset="1" stopColor="#e4e8ff"/>
   </linearGradient>
  </defs>
  <path d="M5 113C48 136 119 119 103 96S48 113 96 123C160 135 298 73 298 54S266 46 273 64Q280 84 331 51"
   stroke="#9487ff" strokeWidth="1.7" strokeDasharray="3 6" strokeLinecap="round" fill="none"/>
  <g transform="rotate(15 218 83)">
   <path d="M185 39H251V124l-8-5-8 5-8-5-9 5-8-5-9 5-8-5-8 5z" fill="url(#paper)" stroke="#a5b0fb" strokeWidth="1.6"/>
   <path d="M197 54h33m-33 13h42m-42 10h36m-36 10h42" stroke="#a0afff" strokeWidth="3.5" strokeLinecap="round"/>
   <circle cx="230" cy="103" r="10" fill="#7761ee"/>
   <path d="m226 103 3 3 5-6" fill="none" stroke="white" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/>
  </g>
  <g className="plane" strokeLinejoin="round">
   <path d="M69 61 223 12 134 84z" fill="url(#fold)"/>
   <path d="M128 82 223 12 126 110z" fill="#4141bf"/>
   <path d="m126 110 39-17-20-13z" fill="#99adff"/>
   <path d="M144 80 223 12 177 121z" fill="url(#wing)"/>
   <path d="M128 82 223 12 144 80 126 110z" fill="#5148d6"/>
   <path d="M70 61 223 12 129 81" fill="none" stroke="white" strokeOpacity=".7" strokeWidth="1.4"/>
  </g>
  <path d="m78 23 3 9 9 3-9 3-3 9-3-9-9-3 9-3zm191 63 3 10 10 3-10 3-3 10-3-10-10-3 10-3z" fill="#795cff"/>
  <circle cx="47" cy="83" r="4" fill="#75baff"/><circle cx="257" cy="27" r="3" fill="#8f99ff"/>
 </svg>
}

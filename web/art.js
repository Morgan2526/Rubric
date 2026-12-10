"use strict";
const strokes = {
 overview:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
 agents:'<rect x="4" y="7" width="16" height="12" rx="3"/><path d="M12 3v4M1 11v4m22-4v4M8 12v1m8-1v1m-6 3h4"/>',
 missions:'<path d="M13 3h7v7c-1 4-4 7-8 9l-7-7c2-4 4-7 8-9Z"/><path d="m6 14-3 1 1-5 4-2m2 10-1 3 5-1 2-4M5 18l-2 3"/><circle cx="15.5" cy="7.5" r="1.5"/>',
 models:'<path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5m-18 5 9 5 9-5"/>',
 book:'<path d="M12 6c-3-2-6-2-10-1v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-4-1-7-1-10 1Zm0 0v14"/>',
 computer:'<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/>',
 panel:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
 shield:'<path d="m12 3 8 3v5c0 5-4 8-8 10-4-2-8-5-8-10V6l8-3Z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
 plus:'<path d="M12 5v14M5 12h14"/>', close:'<path d="m6 6 12 12M18 6 6 18"/>',
 cpu:'<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v4m6-4v4m-6 12v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4"/>',
 network:'<rect x="9" y="3" width="6" height="5" rx="1"/><rect x="2" y="16" width="6" height="5" rx="1"/><rect x="16" y="16" width="6" height="5" rx="1"/><path d="M12 8v4H5v4m7-4h7v4"/>',
 pulse:'<path d="M2 12h4l3-7 5 14 3-7h5"/>', dots:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
 chip:'<path d="m12 3 8 4v10l-8 4-8-4V7l8-4Zm0 9 8-5m-8 5L4 7m8 5v9"/>',
 download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>', menu:'<path d="M3 6h18M3 12h18M3 18h18"/>',
 folder:'<path d="M3 7V5h7l2 3h9v12H3V7Z"/>', edit:'<path d="m4 16-1 5 5-1L20 8l-4-4L4 16Zm9-9 4 4"/>',
 play:'<path d="m7 4 13 8-13 8V4Z"/>', terminal:'<path d="m4 6 6 6-6 6m9 0h7"/>',
 clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v6l4 2"/>', list:'<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
 archive:'<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9m-9 5h4"/>', refresh:'<path d="M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5m-4 4a8 8 0 0 0 14 5l3-3m0 5v-5h-5"/>'
};
function icon(name) {
 return '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(strokes[name]||'')+'</svg>';
}
// Each row is a row of square pixels in a native 18-pixel sprite.
const sprites = {
 manager:['......aa..aa......','......aa..aa......','....aaaaaaaaaa....','...aahhhhhhhhaa...','..aaahhhhhhhhaaa..','.aaaaaddddddaaaaa.','.aaadddddddddda aa.','..aaddhhddhhddaa..','..aaddhhddhhddaa..','...adddddddddda...','...aaaaahhaaaaa...','.....aahhhhaa.....','....aaaaaaaaaa....','...aaahhaahhaaa...','...aaa aaaa aaa...'],
 research:['....aa.......aa...','....aaaa...aaaa...','.....aaaaaaaaa....','...aaahhhhhhaaa...','..aaaahhhhhhaaaa..','.aaaaadddddda aaaa.','.hhdddhhddhhdddhh.','.hhdddhhddhhdddhh.','..aaaadddddda aaa..','...aahhhaaahhaa...','....aaaaaaaaaa....','......ahhhha......','....aaaahhaaaa....','...aaahaaaahaaa...','...aaa......aaa...'],
 code:['.......hhhh.......','.....aaaahaaa.....','....aaaahhaaaa....','...aaaaahhaaaaa...','..hhhhhhhhhhhhhh..','.aaaaaaaaaaaaaaaa.','...adddddddddda...','..aaddhhddhhddaa..','..aaddhhddhhddaa..','...adddddddddda...','...aaaaahhaaaaa...','.....aaahhaaa.....','...aaaahddhaaaa...','..aaaahhddhhaaaa..','..aaa........aaa..'],
 review:['.......aa.........','.......ahhaa......','.........aaa......','....aaaaaaaaaa....','...aaahhhhhhaaa...','..aaaahhhhhhaaaa..','.aaaddddddddddaaa.','.aaaddhhddhhddaaa.','..aaddhhddhhddaa..','...adddddddddda...','....aahhhhhhaa....','.....aaaaaaaa.....','....aaahhhaaaa....','...aaahhahhaaaa...','...aaa......aaa...'],
 custom:['......ahhhha......','......aaaaaa......','....aaaaaaaaaa....','...aahhhhhhhhaa...','...ahhhhhhhhhha...','..aaddddddddddaa..','.aaaddhhddhhddaaa.','.aaaddhhddhhddaaa.','..aaddddddddddaa..','...aaaaahhaaaaa...','.....aahhhhaa.....','....aaaahhaaaa....','...aaahhddhhaaa...','...aaa......aaa...']
};
const colors={manager:['#b8d96b','#ecffac','#35423b'],research:['#a795eb','#dbceff','#36324c'],code:['#e6a46d','#ffdb9b','#493848'],review:['#70c5bc','#b7f3db','#293e48'],custom:['#819fd5','#cee2ff','#2c3b59']};
function bot(kind) {
 const rows=sprites[kind]||sprites.custom, palette=colors[kind]||colors.custom;
 let pixels='';
 rows.forEach((row,y)=>Array.from(row.replaceAll(' ','')).forEach((p,x)=>{
   if('ahd'.includes(p)) pixels+='<rect x="'+x+'" y="'+y+'" width="1" height="1" fill="'+palette['ahd'.indexOf(p)]+'"/>';
 }));
 return '<svg class="bot" aria-hidden="true" viewBox="0 0 18 16" shape-rendering="crispEdges">'+pixels+'</svg>';
}

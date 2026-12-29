const pathIcon=(path,view="0 0 24 24")=>'<svg viewBox="'+view+'" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">'+path+'</svg>';
const stroke=d=>pathIcon('<path d="'+d+'"/>');
const icons={
 sliders:stroke('M3 6h6m4 0h8M3 18h10m4 0h4M3 12h2m4 0h12M9 4v4h4V4zM5 10v4h4v-4zM13 16v4h4v-4z'),
 workspace:stroke('M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2ZM14 3v18'),
 history:stroke('M3 10a9 9 0 1 1 2 8M3 4v6h6m3-3v5l3 2'),
 settings:pathIcon('<circle cx="12" cy="12" r="3.3"/><path d="M9.4 3.4 10 2h4l.7 1.9 2.1 1.2 2.1-.4 2.1 3.6-1.4 1.6v3.7l1.4 1.9-2.1 3.6-2.3-.4-1.9 1.1L14 22h-4l-.8-2.2-2-1.1-2.1.4L3 15.5l1.5-1.9V10L3 8.3l2.1-3.6 2.2.4 2-1.1Z"/>'),
 pip:stroke('M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM12 12h6v5h-6z'),
 down:stroke('M6 9l6 6 6-6'),right:stroke('m9 6 6 6-6 6'),
 monitor:stroke('M4 3.5h16q2 0 2 2V15q0 2-2 2H4q-2 0-2-2V5.5q0-2 2-2ZM12 17v4m-4 0h8'),
 eye:stroke('M1.5 12Q6 4.8 12 4.8T22.5 12Q18 19.2 12 19.2T1.5 12ZM15.4 12a3.4 3.4 0 1 1-6.8 0 3.4 3.4 0 0 1 6.8 0Z'),
 blind:stroke('M3 3l18 18M10 5q7-1 12 7l-3 4M6 7 2 12q5 8 14 6m-6-8a3 3 0 0 0 4 4'),
 expand:stroke('M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5'),
 shrink:stroke('M9 4v5H4m11-5v5h5M4 15h5v5m11-5h-5v5'),
 mic:stroke('M8.5 6a3.5 3.5 0 0 1 7 0v6a3.5 3.5 0 1 1-7 0ZM5 11v1a7 7 0 0 0 14 0v-1m-7 8v3'),
 muted:stroke('M3 3l18 18M5 11v1q1 9 11 6M12 19v3M9 4q4-4 6 2v6m4-1v3'),
 up:stroke('M12 20V4M5 11l7-7 7 7'),x:stroke('M6 6l12 12M6 18 18 6'),
 route:stroke('M5 8a2.5 2.5 0 1 1 0-5 2.5 2.5 0 1 1 0 5Zm14 13a2.5 2.5 0 1 1 0-5 2.5 2.5 0 1 1 0 5ZM8 5.5h9a3.25 3.25 0 0 1 0 6.5H7a3.25 3.25 0 0 0 0 6.5h9'),
 timer:stroke('M12 21a8 8 0 1 1 0-16 8 8 0 0 1 0 16ZM10 2h4m4 5 2-2m-8 8 3-4'),
 check:stroke('m5 12 4.3 4.3L19 7'),
 pulse:stroke('M2 12h5l3-9 4 18 3-9h5'),
 layers:stroke('M2 8l10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5'),
 square:'<svg viewBox="0 0 24 24"><rect x="5" y="5" width="14" height="14" rx="3.5" fill="currentColor"/></svg>',
 play:'<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 5q0-3 3-1.5l11 7q2.4 1.5 0 3L9 20.5q-3 1.5-3-1.5Z"/></svg>',
 pause:'<svg viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="4" width="5" height="16" rx="1.7"/><rect x="14" y="4" width="5" height="16" rx="1.7"/></svg>',
 keyboard:stroke('M4 5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2Zm2 4h.1m4 0h.1m4 0h.1m3.7 0h.1M6 12h.1m4 0h.1m4 0h.1m3.7 0h.1M9 15h6'),
 retry:stroke('M3 10a9 9 0 1 1 2 8M3 4v6h6'),
 info:stroke('M12 22a10 10 0 1 1 0-20 10 10 0 0 1 0 20Zm0-11v5m0-9h.01'),
 search:stroke('M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6'),
 tunes:stroke('M4 8h7m5 0h4M4 16h3m5 0h8M16 8a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Zm-4 8a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Z'),
 star:stroke('m12 3 3 6 6 1-4.5 4.5L18 21l-6-3-6 3 1.5-6.5L3 10l6-1Z'),
 back:stroke('M20 12H4l7-7m-7 7 7 7'),forward:stroke('M4 12h16l-7-7m7 7-7 7'),
 wifi:stroke('M2 8q10-8 20 0M5 12q7-6 14 0M8 16q4-4 8 0m-4 3h.01'),
 question:stroke('M8 9q0-6 6-4 5 3 0 7-2 1-2 3m0 4h.01'),
 cursor:stroke('M4 3l6 17 2.5-7.5L20 10Z'),
 power:stroke('M12 2v10m-6-7a9 9 0 1 0 12 0')
};
export const icon=k=>'<i aria-hidden="true">'+icons[k]+'</i>';
icons.chat=stroke("M6 19 3 22V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3ZM7 9h10M7 13h6");
export function paint(root){
  for(const el of root.querySelectorAll("[data-icon]")) el.innerHTML=icons[el.dataset.icon];
}

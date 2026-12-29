// Everything inside the display is a drawing. The prototype never requests media or input access.
const pathIcon=(path,view="0 0 24 24")=>'<svg viewBox="'+view+'" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">'+path+'</svg>';
const stroke=d=>pathIcon('<path d="'+d+'"/>');
const icons={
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
const icon=k=>'<i aria-hidden="true">'+icons[k]+'</i>';
const brandG='<b class="g">G</b>';
const yt='<b class="yt">'+icon('play')+'</b>';
const apple='<svg viewBox="0 0 20 24" fill="currentColor"><path d="M16 12q0-3 3-5-3-3-6-2L10 6 7 5Q1 5 1 12q0 5 5 10 1 1 4-.4 2-1 4 .1 2 1 5-6-3-1-3-4ZM10 5q0-4 5-5 0 4-5 5"/></svg>';
const dock=[
 '<b class="finder"><span>‿</span></b>',
 '<b class="safari"><span></span></b>',
 '<b class="chromeicon"></b>',
 '<b class="imessage"></b>',
 '<b class="mail">✉</b>',
 '<b class="calendar"><small>MON</small>21</b>',
 '<b class="note"></b>',
 '<b class="maps">➤</b>',
 '<b class="music">♫</b>',
 '<b class="store">A</b>',
 '<b class="terminal">❯_</b>',
 '<b class="dockmage"><img src="mark.svg" alt=""></b>',
 '<b class="bin">▥</b>'
].join('');
document.getElementById("scene").innerHTML=`
 <div class="menubar">${apple}<strong id="appName">Chrome</strong> File &nbsp; Edit &nbsp; View &nbsp; History &nbsp; Bookmarks &nbsp; Window &nbsp; Help
 <span class="spacer"></span><span class="battery"></span>${icon("wifi")}${icon("search")}${icon("tunes")} Mon Dec 21 &nbsp;10:42 AM</div>
 <div id="browser">
   <div class="tabbar"><div class="lights"><b></b><b></b><b></b></div><div class="tab"><span id="tabIcon">${brandG}</span><span id="tabTitle">New Tab</span><span class="spacer"></span>${icon("x")}</div><span class="plus">+</span></div>
   <div class="btoolbar">${icon("back")}${icon("forward")}${icon("retry")}
     <div class="url">${icon("tunes")}<span id="urlText">youtube.com</span><span class="spacer"></span>${icon("star")}</div>
     <div class="profile">J</div><span class="dots">⋮</span>
   </div>
   <div class="newtab">
     <div class="webLinks">Gmail &nbsp; Images <b>⠿</b> <div class="profile">J</div></div>
     <div class="google"><span>G</span><span>o</span><span>o</span><span>g</span><span>l</span><span>e</span></div>
     <div class="search">${icon("search")} Search Google or type a URL<span class="spacer"></span>${icon("mic")}${icon("expand")}</div>
     <div class="quick"><div><span>${yt}</span>YouTube</div><div><span><b class="gmail">M</b></span>Gmail</div><div><span><b class="drive"></b></span>Drive</div><div><span>＋</span>Add shortcut</div></div>
     <div class="pencil">✎</div>
   </div>
   <div class="documentPage">
    <div class="docbar">Project notes <span>Saved</span></div>
    <div class="docpage"><strong>Team meeting</strong>
      <p>Monday, December 21</p>
      <h4>Agenda</h4>
      <ul><li>Review desktop agent prototype</li><li>Try voice commands on a single display</li><li>Share feedback with the team</li></ul>
    </div>
   </div>
   <div class="videoPage">${yt}<strong>YouTube</strong><div class="yt-search">Search <span class="spacer"></span>${icon("search")}</div><div class="profile">J</div>
    <div class="video-grid">${["An afternoon by the lake","The studio sessions","Field notes from Kyoto","Exploring the coast","A room for making things","Cloud atlas"].map(t=>'<div><div class="poster"></div><strong>'+t+'</strong></div>').join("")}</div>
   </div>
 </div>
 <div class="dock">${dock}</div>
 <div id="pointer"><svg viewBox="0 0 30 34"><path fill="#554aea" stroke="white" stroke-width="2" stroke-linejoin="round" d="M2 2l25 15-11 2-5 12Z"/></svg><span>NanoMage</span></div>
`;
function screenStep(step,showPointer){
 const screen=document.getElementById("scene");
 screen.dataset.step=step;
 const loaded=step==="done",doc=step==="document";
 document.getElementById("appName").textContent=step==="start"?"Finder":"Chrome";
 document.getElementById("tabIcon").innerHTML=loaded?yt:doc?icon("workspace"):brandG;
 document.getElementById("tabTitle").textContent=loaded?"YouTube":doc?"Project notes":"New Tab";
 document.getElementById("urlText").textContent=doc?"notes.example/team-meeting":loaded||step==="typed"?"youtube.com":step==="focused"?"":"Search Google or type a URL";
 document.getElementById("pointer").hidden=!showPointer;
}

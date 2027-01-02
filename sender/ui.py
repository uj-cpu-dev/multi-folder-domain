"""The whole page, in one place.

app.py decides things; this file draws them. Keeping the markup here means
a change to how it looks cannot accidentally change who gets email.

HONEST EMPTY STATES

Half of this dashboard is waiting on machinery that does not exist yet —
bounces and replies need an IMAP reader, warm-up needs a policy, lists
need their own tables. Those panels say so, by name, instead of showing a
zero that looks like a measurement. A zero and "not built" look identical
on a screen and mean opposite things, and the one that matters is whether
you can trust the number beside it.

Everything else on the page is read from the ledger, the config and the
DNS gate, so what you see is what the box actually believes.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any

import composeui

E = html.escape

CSS = """
/* Two themes. The rail stays dark in both, so the application keeps one
   face while the work area follows the light you are reading in. */
:root{
  --bg:#f7f6f3; --glow-a:#ece9fb; --glow-b:#e3f2f0;
  --card:#ffffff; --card-2:#f2f1ec; --line:#e5e3dc;
  --ink:#16161c; --soft:#5e6070; --faint:#8d8e9c;
  --top-bg:rgba(247,246,243,.84);
  --c-send:#0d8ba3; --c-reply:#6845c0; --c-bounce:#c42f49;
  --c-warm:#b06318; --c-blue:#2563eb; --c-pink:#bd2676; --c-green:#15825c;
  --good:#15825c; --warn:#86620f; --bad:#c42f49;
  --tint-ok:rgba(21,130,92,.11); --tint-no:rgba(196,47,73,.10);
  --tint-hm:rgba(134,98,15,.13); --tint-ac:rgba(104,69,192,.10);
  --tint-note:rgba(13,139,163,.08);
  --todo-bg:rgba(0,0,0,.014);
  /* A ring or meter track has to be visible against the card it sits on.
     --card-2 is a surface colour and is far too close to white here. */
  --track:#e4e1d8;
  --fill-send:#e2f3f7; --fill-reply:#eee9fb; --fill-warm:#fbeedf;
  --fill-blue:#e6edfd; --fill-green:#e3f3ea;
  --sc-a-bg:#e2f3f7; --sc-a-bd:rgba(13,139,163,.20);
  --sc-b-bg:#eee9fb; --sc-b-bd:rgba(104,69,192,.18);
  --sc-c-bg:#fbeedf; --sc-c-bd:rgba(176,99,24,.20);
  --sc-d-bg:#e6edfd; --sc-d-bd:rgba(37,99,235,.18);
  --chip-bg:#ffffff;
  --grad:linear-gradient(140deg,#0d8ba3,#6845c0);
  --on-grad:#ffffff;
  --rail-card:#ffffff; --rail-card-2:#f2f1ec; --rail-line:#e5e3dc;
  --rail-ink:#16161c; --rail-soft:#5e6070; --rail-active:#e2f3f7;
  --display:"Figtree",ui-sans-serif,-apple-system,system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,monospace;
  color-scheme:light;
}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
  --bg:#09090e; --glow-a:#1b1140; --glow-b:#07211f;
  --card:#111118; --card-2:#16161f; --line:rgba(255,255,255,.075);
  --ink:#f3f4f8; --soft:#8d90a3; --faint:#5f6276;
  --top-bg:rgba(9,9,14,.78);
  --c-send:#22d3ee; --c-reply:#8b5cf6; --c-bounce:#f43f5e;
  --c-warm:#fb923c; --c-blue:#3b82f6; --c-pink:#ec4899; --c-green:#34d399;
  --good:#34d399; --warn:#fbbf24; --bad:#f43f5e;
  --tint-ok:rgba(52,211,153,.14); --tint-no:rgba(244,63,94,.14);
  --tint-hm:rgba(251,191,36,.14); --tint-ac:rgba(139,92,246,.16);
  --tint-note:rgba(34,211,238,.07);
  --todo-bg:rgba(255,255,255,.012);
  --track:#23242e;
  --fill-send:rgba(34,211,238,.10); --fill-reply:rgba(139,92,246,.13);
  --fill-warm:rgba(251,146,60,.10); --fill-blue:rgba(59,130,246,.13);
  --fill-green:rgba(52,211,153,.10);
  /* A 10% wash over near-black is not a colour. These carry a gradient and
     a matching edge so each card reads as its own thing in the dark too. */
  --sc-a-bg:linear-gradient(150deg,rgba(34,211,238,.20),rgba(34,211,238,.05));
  --sc-a-bd:rgba(34,211,238,.30);
  --sc-b-bg:linear-gradient(150deg,rgba(139,92,246,.24),rgba(139,92,246,.06));
  --sc-b-bd:rgba(139,92,246,.32);
  --sc-c-bg:linear-gradient(150deg,rgba(251,146,60,.20),rgba(251,146,60,.05));
  --sc-c-bd:rgba(251,146,60,.30);
  --sc-d-bg:linear-gradient(150deg,rgba(59,130,246,.22),rgba(59,130,246,.05));
  --sc-d-bd:rgba(59,130,246,.30);
  --chip-bg:rgba(255,255,255,.07);
  --rail-card:#15161e; --rail-card-2:#1f202a; --rail-line:rgba(255,255,255,.08);
  --rail-ink:#f1f2f6; --rail-soft:#9093a5; --rail-active:#1f202a;
  --grad:linear-gradient(140deg,#22d3ee,#8b5cf6);
  --on-grad:#06111a;
  color-scheme:dark;
}}
:root[data-theme="dark"]{
  --bg:#09090e; --glow-a:#1b1140; --glow-b:#07211f;
  --card:#111118; --card-2:#16161f; --line:rgba(255,255,255,.075);
  --ink:#f3f4f8; --soft:#8d90a3; --faint:#5f6276;
  --top-bg:rgba(9,9,14,.78);
  --c-send:#22d3ee; --c-reply:#8b5cf6; --c-bounce:#f43f5e;
  --c-warm:#fb923c; --c-blue:#3b82f6; --c-pink:#ec4899; --c-green:#34d399;
  --good:#34d399; --warn:#fbbf24; --bad:#f43f5e;
  --tint-ok:rgba(52,211,153,.14); --tint-no:rgba(244,63,94,.14);
  --tint-hm:rgba(251,191,36,.14); --tint-ac:rgba(139,92,246,.16);
  --tint-note:rgba(34,211,238,.07);
  --todo-bg:rgba(255,255,255,.012);
  --track:#23242e;
  --fill-send:rgba(34,211,238,.10); --fill-reply:rgba(139,92,246,.13);
  --fill-warm:rgba(251,146,60,.10); --fill-blue:rgba(59,130,246,.13);
  --fill-green:rgba(52,211,153,.10);
  /* A 10% wash over near-black is not a colour. These carry a gradient and
     a matching edge so each card reads as its own thing in the dark too. */
  --sc-a-bg:linear-gradient(150deg,rgba(34,211,238,.20),rgba(34,211,238,.05));
  --sc-a-bd:rgba(34,211,238,.30);
  --sc-b-bg:linear-gradient(150deg,rgba(139,92,246,.24),rgba(139,92,246,.06));
  --sc-b-bd:rgba(139,92,246,.32);
  --sc-c-bg:linear-gradient(150deg,rgba(251,146,60,.20),rgba(251,146,60,.05));
  --sc-c-bd:rgba(251,146,60,.30);
  --sc-d-bg:linear-gradient(150deg,rgba(59,130,246,.22),rgba(59,130,246,.05));
  --sc-d-bd:rgba(59,130,246,.30);
  --chip-bg:rgba(255,255,255,.07);
  --rail-card:#15161e; --rail-card-2:#1f202a; --rail-line:rgba(255,255,255,.08);
  --rail-ink:#f1f2f6; --rail-soft:#9093a5; --rail-active:#1f202a;
  --grad:linear-gradient(140deg,#22d3ee,#8b5cf6);
  --on-grad:#06111a;
  color-scheme:dark;
}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--display);
  font-size:14px;line-height:1.55;-webkit-font-smoothing:antialiased;
  background-image:
    radial-gradient(800px 420px at 18% -8%,var(--glow-a),transparent 65%),
    radial-gradient(760px 420px at 88% 4%,var(--glow-b),transparent 62%);
  background-attachment:fixed}
h1,h2,h3{margin:0;text-wrap:balance}
.mono{font-family:var(--mono);font-size:.85em;letter-spacing:-.02em}
:focus-visible{outline:2px solid var(--c-send);outline-offset:2px;border-radius:8px}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
button{font:inherit;color:inherit}
a{color:var(--c-send)}

.top{display:flex;align-items:center;gap:16px;padding:12px 20px;
  border-bottom:1px solid var(--line);position:sticky;top:0;z-index:20;
  background:var(--top-bg);backdrop-filter:blur(14px);flex-wrap:wrap}
.logo{display:flex;align-items:center;gap:10px;flex:none}
.logo .mk{width:32px;height:32px;border-radius:10px;display:grid;place-items:center;
  font-weight:800;font-size:12px;color:var(--on-grad);background:var(--grad)}
.logo b{font-size:15.5px;font-weight:700;letter-spacing:-.02em}
.topnav{display:flex;gap:4px;flex-wrap:wrap}
.topnav button{background:none;border:0;font-size:13.5px;font-weight:500;
  color:var(--soft);padding:7px 12px;border-radius:9px;cursor:pointer}
.topnav button:hover{color:var(--ink);background:var(--card)}
.topnav button[aria-current="page"]{color:var(--c-send);font-weight:600}
.grow{flex:1}
.iconbtn{width:34px;height:34px;border-radius:50%;background:var(--card);
  border:1px solid var(--line);display:grid;place-items:center;cursor:pointer;flex:none}
.iconbtn svg{width:15px;height:15px;stroke:var(--soft);fill:none;stroke-width:1.9;
  stroke-linecap:round;stroke-linejoin:round}
.iconbtn:hover svg{stroke:var(--ink)}
.testrow td{opacity:.72}
.t-dark{display:none}
:root[data-theme="dark"] .t-dark{display:block}
:root[data-theme="dark"] .t-light{display:none}
@media(prefers-color-scheme:dark){
  :root:not([data-theme="light"]) .t-dark{display:block}
  :root:not([data-theme="light"]) .t-light{display:none}}
.me{display:flex;align-items:center;gap:9px;background:var(--card);
  border:1px solid var(--line);border-radius:999px;padding:4px 12px 4px 4px}
.me .av{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;
  font-weight:700;font-size:12px;color:var(--on-grad);
  background:linear-gradient(140deg,var(--c-warm),var(--c-pink))}
.me b{font-size:13px;font-weight:600}
@media(max-width:900px){.me b{display:none}}

.frame{display:flex;align-items:flex-start;gap:16px;padding:16px 20px 60px}
.side{width:244px;flex:none;position:sticky;top:76px}
.panel{flex:1;min-width:0}
@media(max-width:980px){.frame{flex-direction:column;padding:12px 16px 50px}
  .side{width:100%;position:static}}

/* the rail keeps its own palette in both themes */
.navcard{background:var(--rail-card);border:1px solid var(--rail-line);
  border-radius:16px;padding:8px;margin-bottom:14px;color:var(--rail-ink)}
.navitem{display:flex;align-items:center;gap:11px;width:100%;background:none;
  border:0;padding:9px 10px;border-radius:11px;cursor:pointer;color:var(--rail-soft);
  font-size:13.5px;text-align:left}
.navitem:hover{background:var(--rail-card-2);color:var(--rail-ink)}
.navitem[aria-current="page"]{background:var(--rail-active);color:var(--rail-ink);
  font-weight:600}
.navitem[aria-current="page"] .ico{border-color:transparent;background:var(--grad)}
.navitem[aria-current="page"] .ico svg{stroke:var(--on-grad)}
.ico{width:26px;height:26px;border-radius:8px;background:var(--rail-card-2);
  border:1px solid var(--rail-line);display:grid;place-items:center;flex:none}
.ico svg{width:14px;height:14px;stroke:var(--rail-soft);fill:none;stroke-width:1.8;
  stroke-linecap:round;stroke-linejoin:round}
.cnt{margin-left:auto;font-size:11px;color:var(--rail-soft);
  font-variant-numeric:tabular-nums}
.domlist{padding:2px 4px 6px}
.domrow{display:flex;align-items:center;gap:10px;width:100%;background:none;
  border:0;padding:7px 8px;border-radius:10px;cursor:pointer;text-align:left;
  text-decoration:none;box-sizing:border-box}
.domrow:hover,.domrow[aria-pressed="true"]{background:var(--rail-card-2)}
.domrow[aria-pressed="true"] .dnm{color:var(--rail-ink);font-weight:600}
.domav{width:26px;height:26px;border-radius:9px;flex:none;display:grid;
  place-items:center;font-size:10px;font-weight:700;color:#0a0a12}
.dmeta{flex:1;min-width:0}
.dnm{display:block;font-size:12px;color:var(--rail-soft);font-family:var(--mono);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dsub{display:block;font-size:10px;color:var(--rail-soft);opacity:.72}
.st{width:7px;height:7px;border-radius:50%;flex:none;display:inline-block}
.inscope{display:inline-flex;align-items:center;gap:8px;padding:5px 11px 5px 7px;
  border-radius:99px;background:var(--card);border:1px solid var(--line);
  font-size:12px;color:var(--soft);text-decoration:none;white-space:nowrap}
.inscope b{color:var(--ink);font-weight:600;font-family:var(--mono);
  font-size:11.5px}
.inscope .dotx{width:8px;height:8px;border-radius:50%;flex:none}
.inscope .clear{color:var(--soft);font-size:14px;line-height:1;opacity:.6}
.inscope:hover .clear{opacity:1}
@media(max-width:700px){.inscope b{display:none}}
.flagline{display:flex;gap:8px;align-items:flex-start;font-size:12px;
  line-height:1.45;color:var(--soft)}
.flagline + .flagline{margin-top:7px}
/* (12px x 1.45 - 7px) / 2 — centred on the FIRST line, so a wrapping
   line keeps its dot beside the words it belongs to. */
.flagline .st{margin-top:5px}
.st.ok{background:var(--good)} .st.hm{background:var(--warn)}
.st.no{background:var(--bad)} .st.off{background:var(--faint)}
.navcard .st.off{background:var(--rail-soft)}

.card{background:var(--card);border:1px solid var(--line);border-radius:16px;
  padding:16px 18px;margin-bottom:14px}
.ch{display:flex;align-items:center;gap:10px;margin-bottom:14px;flex-wrap:wrap}
.ch h2{font-size:14px;font-weight:600}
.grid2{display:grid;grid-template-columns:1.65fr 1fr;gap:14px;align-items:start}
.grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;align-items:start}
.grid2>*,.grid4>*{min-width:0}
@media(max-width:1080px){.grid2{grid-template-columns:1fr}
  .grid4{grid-template-columns:repeat(2,1fr)}}
@media(max-width:560px){.grid4{grid-template-columns:1fr}}

/* Each measure carries its own soft tint, so colour is spread across the
   page rather than pooling in the one chart. */
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:14px}
@media(max-width:1080px){.cards{grid-template-columns:repeat(2,1fr)}}
@media(max-width:480px){.cards{grid-template-columns:1fr}}
.sc{border-radius:16px;padding:15px 16px;border:1px solid var(--line)}
.sc .ic2{width:28px;height:28px;border-radius:9px;background:var(--chip-bg);
  display:grid;place-items:center;margin-bottom:10px}
.sc .ic2 svg{width:14px;height:14px;fill:none;stroke-width:1.9;
  stroke-linecap:round;stroke-linejoin:round}
.sc .lb{font-size:11.5px;color:var(--soft)}
.sc .vl{font-size:25px;font-weight:700;letter-spacing:-.025em;line-height:1.2;
  font-variant-numeric:tabular-nums}
.sc .sb{font-size:11px;color:var(--faint);margin-top:1px}
.sc-a{background:var(--sc-a-bg);border-color:var(--sc-a-bd)}
.sc-a .ic2 svg{stroke:var(--c-send)}
.sc-b{background:var(--sc-b-bg);border-color:var(--sc-b-bd)}
.sc-b .ic2 svg{stroke:var(--c-reply)}
.sc-c{background:var(--sc-c-bg);border-color:var(--sc-c-bd)}
.sc-c .ic2 svg{stroke:var(--c-warm)}
.sc-d{background:var(--sc-d-bg);border-color:var(--sc-d-bd)}
.sc-d .ic2 svg{stroke:var(--c-blue)}
.mini.tint-a{background:var(--fill-send)} .mini.tint-b{background:var(--fill-reply)}
.mini.tint-c{background:var(--fill-green)} .mini.tint-d{background:var(--fill-blue)}

.strip{display:grid;grid-template-columns:repeat(4,1fr);gap:22px}
@media(max-width:860px){.strip{grid-template-columns:repeat(2,1fr);gap:16px}}
@media(max-width:420px){.strip{grid-template-columns:1fr}}
.stat .lab{display:flex;align-items:baseline;gap:8px;font-size:12.5px;color:var(--soft)}
.stat .val{margin-left:auto;font-size:15px;font-weight:700;color:var(--ink);
  font-variant-numeric:tabular-nums}
.meter{height:4px;border-radius:3px;background:var(--track);margin-top:9px;
  overflow:hidden}
.meter i{display:block;height:100%;border-radius:3px}

.chartbox{overflow-x:auto;max-width:100%}
.chartbox svg{display:block}
.legend{display:flex;gap:16px;flex-wrap:wrap;font-size:11.5px;color:var(--soft);
  margin-top:10px}
.legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
.ringwrap{display:grid;place-items:center;padding:4px 0 10px;position:relative}
.ringmid{position:absolute;text-align:center}
.ringmid b{display:block;font-size:27px;font-weight:700;letter-spacing:-.025em;
  font-variant-numeric:tabular-nums}
.ringmid span{font-size:11px;color:var(--soft)}
.ringkeys{display:grid;grid-template-columns:1fr 1fr;gap:7px 12px;font-size:11.5px}
.ringkeys div{display:flex;align-items:center;gap:7px;color:var(--soft)}
.ringkeys b{margin-left:auto;color:var(--ink);font-weight:600;
  font-variant-numeric:tabular-nums}

.mini{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:15px}
.mini .t{font-size:12.5px;color:var(--soft)}
.mini .pc{font-size:12.5px;font-weight:700;margin:2px 0 6px}
.mini .arcwrap{display:grid;place-items:center;position:relative;margin:2px 0}
.mini .big{text-align:center;font-size:19px;font-weight:700;letter-spacing:-.02em;
  font-variant-numeric:tabular-nums;margin-top:6px}
.mini .link{display:block;text-align:center;font-size:11.5px;color:var(--soft);
  margin-top:7px;padding-bottom:5px;border-bottom:2px solid;width:84px;
  margin-inline:auto}

.feed{display:flex;flex-direction:column;gap:7px}
.fitem{display:flex;align-items:center;gap:11px;background:var(--card-2);
  border:1px solid var(--line);border-radius:12px;padding:9px 11px}
.fico{width:30px;height:30px;border-radius:9px;flex:none;display:grid;
  place-items:center;font-size:12px;font-weight:700;color:#fff}
.fbody{flex:1;min-width:0}
.fbody b{display:block;font-size:12.5px;font-weight:600;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
.fbody span{font-size:10.5px;color:var(--faint);font-family:var(--mono)}

.tbl{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:12.8px}
th{text-align:left;font-size:10px;font-weight:600;color:var(--faint);
  text-transform:uppercase;letter-spacing:.06em;padding:0 8px 8px;
  border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:9px 8px;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:0}
td.r{text-align:right;font-variant-numeric:tabular-nums}
td.dim{color:var(--soft)}
.pill{display:inline-block;font-size:10px;font-weight:600;padding:2px 8px;
  border-radius:999px;white-space:nowrap}
.p-ok{background:var(--tint-ok);color:var(--good)}
.p-no{background:var(--tint-no);color:var(--bad)}
.p-hm{background:var(--tint-hm);color:var(--warn)}
.p-id{background:var(--card-2);color:var(--soft)}
.p-ac{background:var(--tint-ac);color:var(--c-reply)}
.btn{font-size:12.5px;font-weight:600;padding:7px 14px;border-radius:10px;
  border:1px solid var(--line);background:var(--card-2);cursor:pointer}
.btn:hover{border-color:var(--soft)}
.btn.pri{background:var(--grad);border-color:transparent;color:var(--on-grad)}
.btn:disabled{opacity:.4;cursor:not-allowed}
.proxyform{margin-top:10px}
.proxyform label{display:block;font-size:11px;font-weight:600;
  letter-spacing:.04em;text-transform:uppercase;color:var(--faint);
  margin-bottom:5px}
.proxyform input{width:100%;font:inherit;font-size:13px;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
  padding:9px 11px;border:1px solid var(--line);border-radius:9px;
  background:var(--bg);color:var(--ink)}
.prow{display:flex;gap:8px;margin-top:9px;flex-wrap:wrap}\n.proxyform textarea{width:100%;font:inherit;font-size:13px;\n  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;\n  padding:9px 11px;border:1px solid var(--line);border-radius:9px;\n  background:var(--bg);color:var(--ink);resize:vertical}
select,input[type=text],input[type=file]{background:var(--card-2);
  border:1px solid var(--line);border-radius:10px;color:var(--ink);font:inherit;
  font-size:12.5px;padding:7px 10px;max-width:100%}
label.lbl{display:block;font-size:10px;font-weight:600;color:var(--faint);
  text-transform:uppercase;letter-spacing:.06em;margin-bottom:5px}
.note{border-left:2px solid var(--c-send);background:var(--tint-note);
  padding:10px 13px;border-radius:0 10px 10px 0;font-size:12.3px;margin-bottom:12px}
.note.bad{border-left-color:var(--bad);background:var(--tint-no)}
.note.warn{border-left-color:var(--warn);background:var(--tint-hm)}
.note.good{border-left-color:var(--good);background:var(--tint-ok)}
.note:last-child{margin-bottom:0}
.env{border:1px solid var(--line);border-radius:12px;overflow:hidden}
.env .hd{background:var(--card-2);padding:10px 13px;font-size:11.5px;
  border-bottom:1px solid var(--line)}
.env .hd div{display:flex;gap:8px;margin:1px 0}
.env .hd i{font-style:normal;color:var(--faint);width:46px;flex:none}
.env .bd{padding:13px;white-space:pre-wrap;font-family:var(--mono);font-size:11.8px;
  line-height:1.7;color:var(--soft)}
.view{display:none} .view.on{display:block}
.ribbon{background:var(--card);border:1px solid var(--line);border-radius:12px;
  padding:7px 14px;font-size:11.5px;color:var(--soft);text-align:center;
  margin:0 20px 2px}
.ribbon.r-live{background:var(--tint-no);border-color:var(--bad);
  color:var(--bad);font-weight:600;letter-spacing:.01em}
.ribbon.r-test{background:var(--tint-hm);border-color:var(--line);
  color:var(--warn)}
.scopetag{display:inline-flex;align-items:center;gap:7px;font-size:11.5px;
  background:var(--card);border:1px solid var(--line);border-radius:999px;
  padding:4px 11px;color:var(--soft)}

/* Not built yet. Deliberately flat and grey: an empty state must not be
   mistakable for a measurement of zero. */
.todo{border:1px dashed var(--line);border-radius:14px;padding:18px;
  background:var(--todo-bg)}
.todo b{display:block;font-size:13px;color:var(--soft);margin-bottom:3px}
.todo p{margin:0;font-size:12.3px;color:var(--faint)}
.todo .tag{display:inline-block;margin-bottom:8px;font-size:9.5px;font-weight:700;
  letter-spacing:.07em;text-transform:uppercase;color:var(--faint);
  border:1px solid var(--line);border-radius:999px;padding:2px 9px}
"""

ICONS = {
    "dash": '<rect x="3" y="3" width="7" height="8" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="11" width="7" height="10" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/>',
    "send": '<path d="M22 2 11 13M22 2l-7 20-4-9-9-4z"/>',
    "lists": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    "messages": '<path d="M4 4h16v12H7l-3 3z"/>',
    "suppressed": '<path d="M18 6 6 18M6 6l12 12"/>',
    "network": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18a15 15 0 0 1 0-18"/>',
    "activity": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M4.9 4.9 7 7m10 10 2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>',
    "domains": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18a15 15 0 0 1 0-18"/>',
}

MAX_DOMAINS = 10

SECTIONS = [("dash", "Dashboard"), ("messages", "Compose"),
            ("lists", "Lists"), ("network", "Network"),
            ("suppressed", "Suppressed"),
            ("activity", "Activity"), ("settings", "Settings")]


def todo(tag: str, title: str, needs: str) -> str:
    return (f'<div class=todo><span class=tag>{E(tag)}</span>'
            f'<b>{E(title)}</b><p>{E(needs)}</p></div>')


def _ring(pct: float, colour: str, size: int = 92, w: int = 7) -> str:
    r = size / 2 - w / 2 - 3
    circ = 2 * 3.14159 * r
    frac = max(0.0, min(1.0, pct))
    on = frac * circ
    # A round line-cap still paints a dot at zero length, which reads as a
    # tiny measurement rather than none. Draw the track alone instead.
    arc = ""
    if frac > 0.001:
        arc = (f'<circle cx="{size/2}" cy="{size/2}" r="{r:.1f}" fill="none" '
               f'stroke="{colour}" stroke-width="{w}" stroke-linecap="round" '
               f'stroke-dasharray="{on:.1f} {circ:.1f}" '
               f'transform="rotate(-90 {size/2} {size/2})"/>')
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}">'
            f'<circle cx="{size/2}" cy="{size/2}" r="{r:.1f}" fill="none" '
            f'stroke="var(--track)" stroke-width="{w}"/>{arc}</svg>')


def _mini(title: str, pct_label: str, pct: float, colour: str, big: str,
          foot: str = "", tint: str = "") -> str:
    """A ring only where a fraction means something. The foot line says what
    the ring is a fraction OF, which is the part a bare percentage hides."""
    return (f'<div class="mini {tint}"><div class=t>{E(title)}</div>'
            f'<div class=pc style="color:{colour}">{E(pct_label)}</div>'
            f'<div class=arcwrap>{_ring(pct, colour)}</div>'
            f'<div class=big>{E(big)}</div>'
            f'<span class=link style="color:var(--faint);border-color:var(--line)">'
            f'{E(foot)}</span></div>')


# ── the chart, from the ledger ───────────────────────────────────────

def chart(history: list[dict[str, Any]], send_days: list[int]) -> str:
    """Real rows. A day with nothing is drawn as a stub, not skipped."""
    L, R, T, B = 44, 636, 18, 206
    peak = max([h["sent"] + h["failed"] for h in history] + [1])
    top = max(4, peak + max(1, peak // 4))
    out = []
    for i in range(5):
        y = T + (B - T) * i / 4
        v = round(top - top * i / 4)
        out.append(f'<line x1="{L}" y1="{y:.1f}" x2="{R}" y2="{y:.1f}" '
                   f'stroke="var(--line)"/>'
                   f'<text x="{L-9}" y="{y+3.5:.1f}" text-anchor="end" font-size="10" '
                   f'fill="var(--faint)">{v}</text>')
    w = (R - L) / max(1, len(history))
    bw = max(4.0, w * 0.46)
    for i, h in enumerate(history):
        cx = L + i * w + w / 2
        sending_day = h["weekday"] in send_days
        if not h["sent"] and not h["failed"]:
            col = "var(--track)" if sending_day else "transparent"
            out.append(f'<rect x="{cx-bw:.1f}" y="{B-4}" width="{bw*2:.1f}" '
                       f'height="4" rx="1.5" fill="{col}"><title>{E(h["day"])}'
                       f' — nothing sent</title></rect>')
            continue
        h_ok = (B - T) * h["sent"] / top
        h_bad = (B - T) * h["failed"] / top
        if h["sent"]:
            out.append(f'<rect x="{cx-bw-1:.1f}" y="{B-h_ok:.1f}" width="{bw:.1f}" '
                       f'height="{h_ok:.1f}" rx="2.5" fill="var(--c-send)">'
                       f'<title>{E(h["day"])}: {h["sent"]} sent</title></rect>')
        if h["failed"]:
            out.append(f'<rect x="{cx+1:.1f}" y="{B-h_bad:.1f}" width="{bw:.1f}" '
                       f'height="{h_bad:.1f}" rx="2.5" fill="var(--c-bounce)">'
                       f'<title>{E(h["day"])}: {h["failed"]} failed</title></rect>')
    if history:
        out.append(f'<text x="{L}" y="{B+26}" font-size="10" fill="var(--faint)">'
                   f'{E(history[0]["day"][5:])}</text>'
                   f'<text x="{R}" y="{B+26}" text-anchor="end" font-size="10" '
                   f'fill="var(--faint)">{E(history[-1]["day"][5:])}</text>')
    return ('<div class=chartbox><svg viewBox="0 0 660 240" width="660" height="240" '
            'role="img" aria-label="Messages sent per day over the last 30 days.">'
            + "".join(out) + "</svg></div>")


# ── sidebar ──────────────────────────────────────────────────────────

def sidebar(ledger, ids: dict, gate, now: datetime, active: str,
            scope: str = "") -> str:
    nav = []
    for key, label in SECTIONS:
        cur = ' aria-current="page"' if key == active else ""
        nav.append(f'<button class=navitem{cur} onclick="go(\'{key}\')">'
                   f'<span class=ico><svg viewBox="0 0 24 24">{ICONS[key]}</svg>'
                   f'</span>{E(label)}</button>')

    rows = []
    palette = [("var(--c-green)", "var(--c-send)"), ("var(--c-warm)", "var(--c-pink)"),
               ("var(--c-blue)", "var(--c-reply)")]
    caps = ledger.cfg["_caps"] if ledger else {}
    total = sum(caps.values()) if caps else 0
    rows.append(
        f'<a class=domrow href="/?tab={E(active)}"'
        f' aria-pressed="{"false" if scope else "true"}">'
        '<span class=domav style="background:linear-gradient(140deg,'
        'var(--c-send),var(--c-reply))">ALL</span><span class=dmeta>'
        '<span class=dnm style="font-family:var(--display);font-size:13px">'
        f'All domains</span><span class=dsub>{total} a day combined, '
        f'{len(ids)} of {MAX_DOMAINS} used</span></span>'
        '<span class="st off"></span></a>')
    for i, (name, who) in enumerate(sorted(ids.items())):
        a, b = palette[i % len(palette)]
        try:
            check = gate.check(who.domain) if gate else None
            dot = "ok" if (check and check.ready) else "no"
            sub = ("all records present" if (check and check.ready)
                   else "cannot send — records missing")
        except Exception:                                      # noqa: BLE001
            dot, sub = "hm", "DNS could not be checked"
        rows.append(
            f'<a class=domrow href="/?tab={E(active)}&domain={E(name)}"'
            f' aria-pressed="{"true" if scope == name else "false"}">'
            f'<span class=domav style="background:'
            f'linear-gradient(140deg,{a},{b})">'
            f'{E(who.domain[:2].upper())}</span><span class=dmeta>'
            f'<span class=dnm>{E(who.domain)}</span>'
            f'<span class=dsub>{E(sub)}</span></span>'
            f'<span class="st {dot}"></span></a>')

    allowed, _why, detail = (
        ledger.window_state(now, scope) if ledger else (False, "", "no config"))

    # Two different facts, kept apart. The mode is a setting that does
    # not change during a day. Whether today's test copy has gone is a
    # task, and it clears when it is done.
    flags = [(("ok" if allowed else "hm"), detail)]
    if ledger:
        mode = ledger.cfg.get("mode", "?")
        if mode == "test":
            flags.append(("hm", "test mode \u2014 only testRecipients"))
        else:
            flags.append(("no", "LIVE \u2014 real addresses"))
        owed = [ids[n].domain for n in sorted(ids)
                if not ledger.tested_today(n, now)] if ids else []
        if mode == "test" or owed:
            if owed and len(owed) == len(ids):
                flags.append(("hm", "test copy not sent yet today"))
            elif owed:
                flags.append(("hm", "no test copy yet: "
                              + ", ".join(owed)))
            else:
                flags.append(("ok", "test copy sent today"))
    return (
        '<aside class=side>'
        f'<div class=navcard>{"".join(nav)}</div>'
        '<div class=navcard>'
        '<div class=navitem style="cursor:default">'
        f'<span class=ico><svg viewBox="0 0 24 24">{ICONS["domains"]}</svg></span>'
        f'Domains<span class=cnt>{len(ids)}</span></div>'
        f'<div class=domlist>{"".join(rows)}</div></div>'
        '<div class="navcard" style="padding:14px">'
        + "".join(f'<div class=flagline><span class="st {cls}"></span>'
                  f'<span>{E(word)}</span></div>' for cls, word in flags)
        + '</div></aside>')


# ── dashboard ────────────────────────────────────────────────────────

def dashboard(ledger, ids: dict, gate, now: datetime) -> str:
    t = ledger.today(now)
    used, allow = t["used"], t["allowance"]
    pct = 0 if allow <= 0 else used / allow

    # How far through today's sending window we are. Only meaningful on a
    # sending day inside the window; otherwise the ring stays empty and the
    # label says why, rather than drawing a fraction of nothing.
    local = now.astimezone(ledger.tz)
    start, end = ledger.cfg["_start"], ledger.cfg["_end"]
    minute = local.hour * 60 + local.minute
    open_now, _code, _why = ledger.window_state(now)
    if open_now and end > start:
        win_pct = (minute - start) / (end - start)
        left = end - minute
        win_label = f"{left // 60}h {left % 60}m left"
    else:
        win_pct, win_label = 0.0, "shut"

    PATHS = {
        "up": '<path d="M22 2 11 13M22 2l-7 20-4-9-9-4z"/>',
        "left": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
        "cap": '<path d="M4 7h16"/><path d="M12 11v8"/><path d="m8 15 4-4 4 4"/>',
        "out": '<path d="M18 6 6 18M6 6l12 12"/>',
    }
    cards = ""
    for cls, icon, label, val, sub in [
        ("sc-a", "up", "Sent today", used, f"of {allow} allowed"),
        ("sc-b", "left", "Left today", t["remaining"],
         "resets at midnight " + E(ledger.cfg["timezone"])),
        ("sc-c", "cap", "Provider ceiling", t["providerDailyLimit"],
         "a day, across every mailbox"),
        ("sc-d", "out", "Opted out", t["suppressed"],
         "never mailed again"),
    ]:
        cards += (f'<div class="sc {cls}"><div class=ic2>'
                  f'<svg viewBox="0 0 24 24">{PATHS[icon]}</svg></div>'
                  f'<div class=lb>{E(label)}</div><div class=vl>{val}</div>'
                  f'<div class=sb>{sub}</div></div>')

    drows = ""
    for name in sorted(ledger.cfg["_caps"]):
        who = ids.get(name)
        counts = t["bySender"].get(name, {})
        sent = counts.get("sent", 0) + counts.get("sending", 0)
        failed = counts.get("failed", 0)
        state, cls = "sending", "p-ok"
        if who and gate:
            try:
                if not gate.check(who.domain).ready:
                    state, cls = "cannot send", "p-no"
            except Exception:                                  # noqa: BLE001
                state, cls = "DNS unknown", "p-hm"
        drows += (f'<tr><td class=mono>{E(who.domain) if who else E(name)}</td>'
                  f'<td><span class="pill {cls}">{E(state)}</span></td>'
                  f'<td class=r>{sent} / {ledger.cfg["_caps"][name]}</td>'
                  f'<td class=r>{failed}</td>'
                  f'<td class=r>{t["lastHour"].get(name,0)} / '
                  f'{t["hourlyLimits"][name]}</td></tr>')

    recent = ledger.recent(6)
    if recent:
        feed = ""
        for r in recent:
            if r["status"] == "sent":
                col, chip, cls = "var(--c-green)", "sent", "p-ok"
            elif r["status"] == "failed":
                col, chip, cls = "var(--c-bounce)", "failed", "p-no"
            else:
                col, chip, cls = "var(--c-warm)", "sending", "p-hm"
            line = r["error"] or r["message_id"] or r["at"][:19].replace("T", " ")
            feed += (f'<div class=fitem><span class=fico style="background:{col}">'
                     f'{E(r["sender"][:2].upper())}</span><span class=fbody>'
                     f'<b>{E(r["recipient"])}</b><span>{E(line[:64])}</span></span>'
                     f'<span class="pill {cls}">{E(chip)}</span></div>')
        feed_card = f'<div class=card><div class=ch><h2>Latest</h2></div>' \
                    f'<div class=feed>{feed}</div></div>'
    else:
        feed_card = ('<div class=card><div class=ch><h2>Latest</h2></div>'
                     + todo("empty", "Nothing has been sent yet",
                            "The first message you send appears here, newest "
                            "first, with what the provider said about it.")
                     + '</div>')

    clamp = ""
    if ledger.clamped_from is not None:
        clamp = (f'<div class="note warn"><b>The daily cap asks for '
                 f'{ledger.clamped_from}</b>, above the provider ceiling of '
                 f'{t["providerDailyLimit"]}. Using {allow}.</div>')

    return (
        clamp +
        f'<div class=ch style="margin-bottom:10px"><h2>Today</h2>'
        f'<span class=scopetag id=scopetag><span class="st off"></span>'
        f'<span id=scopename>All domains</span></span></div>'
        f'<div class=cards>{cards}</div>'

        '<div class=grid2>'
        f'<div class=card><div class=ch><h2>Sent by day</h2>'
        f'<span class=scopetag style="margin-left:auto">last 30 days</span></div>'
        f'{chart(ledger.history(now, 30), ledger.cfg["sendDays"])}'
        '<div class=legend><span><i style="background:var(--c-send)"></i>sent</span>'
        '<span><i style="background:var(--c-bounce)"></i>failed</span>'
        '<span><i style="background:var(--track)"></i>a sending day with nothing on it</span>'
        '</div>'
        '<div class="note" style="margin-top:12px">Delivery and bounce rates are '
        'not in here yet &mdash; the ledger records what the provider accepted, '
        'not what happened afterwards. That needs the inbox reader.</div></div>'

        f'<div class=card><div class=ch><h2>Today&rsquo;s allowance</h2></div>'
        f'<div class=ringwrap>{_ring(pct, "var(--c-send)", 196, 15)}'
        f'<div class=ringmid><b>{used}</b><span>of {allow} sent</span></div></div>'
        f'<div class=ringkeys>'
        f'<div><span class="st" style="background:var(--c-send)"></span>Sent'
        f'<b>{used}</b></div>'
        f'<div><span class="st" style="background:var(--c-reply)"></span>Left'
        f'<b>{t["remaining"]}</b></div>'
        f'<div><span class="st" style="background:var(--c-warm)"></span>Ceiling'
        f'<b>{t["providerDailyLimit"]}</b></div>'
        f'<div><span class="st" style="background:var(--c-blue)"></span>Opted out'
        f'<b>{t["suppressed"]}</b></div></div></div></div>'

        '<div class=grid4 style="margin-bottom:14px">'
        + _mini("Today's cap", f"{pct*100:.0f}%", pct, "var(--c-send)",
                f"{used} / {allow}", "resets at midnight", "tint-a")
        + _mini("Window", f"{win_pct*100:.0f}%", win_pct, "var(--c-reply)",
                win_label, E(ledger.window_text()), "tint-b")
        + f'<div class=mini><div class=t>Deliverability</div>'
          f'<div class=pc style="color:var(--faint)">&mdash;</div>'
          f'<div class=arcwrap>{_ring(0, "var(--card-2)")}</div>'
          f'<div class=big style="color:var(--faint)">no data</div>'
          f'<span class=link style="color:var(--faint);border-color:var(--line)">'
          f'needs inbox</span></div>'
        + f'<div class=mini><div class=t>Reply rate</div>'
          f'<div class=pc style="color:var(--faint)">&mdash;</div>'
          f'<div class=arcwrap>{_ring(0, "var(--card-2)")}</div>'
          f'<div class=big style="color:var(--faint)">no data</div>'
          f'<span class=link style="color:var(--faint);border-color:var(--line)">'
          f'needs inbox</span></div>'
        + '</div>'

        '<div class=grid2>'
        f'<div class=card><div class=ch><h2>Where each domain stands</h2></div>'
        f'<div class=tbl><table><thead><tr><th>Domain</th><th>State</th>'
        f'<th class=r>Today</th><th class=r>Failed</th><th class=r>Last hour</th>'
        f'</tr></thead><tbody>{drows}</tbody></table></div>'
        '<div class="note" style="margin-top:12px">Bounce and reply rates per '
        'domain, warm-up and automatic pausing are not built. Until they are, '
        'a cap only moves when you move it.</div></div>'
        f'{feed_card}</div>')


# ── other sections ───────────────────────────────────────────────────

def send_view(ledger, ids: dict, msgs: dict, note: str = "") -> str:
    recips = sorted(ledger.cfg["testRecipients"])
    if not recips:
        return ('<div class=card>' + todo(
            "blocked", "No test recipients",
            "sender.json lists nobody in testRecipients, so there is no "
            "address this button is allowed to reach.") + '</div>')
    sel_s = "".join(f'<option value="{E(n)}">{E(n)} &mdash; '
                    f'{E(ids[n].address) if n in ids else ""}</option>'
                    for n in sorted(ids))

    # Show the message that will actually be sent, rendered for the first
    # test address, so the preview and the send cannot differ.
    preview = ""
    for name, who in sorted(ids.items()):
        m = msgs.get(getattr(who, "message", ""))
        if not m:
            continue
        try:
            import messages as _m
            subj, body = m.render(_m.sample_row(m, recips[0]))
            preview += (f'<div class=env style="margin-bottom:13px">'
                        f'<div class=hd>'
                        f'<div><i>From</i><span>{E(who.header)}</span></div>'
                        f'<div><i>To</i><span>{E(recips[0])}</span></div>'
                        f'<div><i>Subject</i><span>{E(subj)}</span></div></div>'
                        f'<div class=bd>{E(body)}</div></div>')
        except Exception as exc:                               # noqa: BLE001
            preview += (f'<div class="note bad">{E(who.domain)} cannot be '
                        f'tested from here: {E(str(exc))}</div>')
    sel_r = "".join(f'<option value="{E(r)}">{E(r)}</option>' for r in recips)
    msg = f'<div class="note">{E(note)}</div>' if note else ""
    return (
        f'{msg}'
        '<div class=card><div class=ch><h2>Send a test</h2></div>'
        '<p style="font-size:12.5px;color:var(--soft);margin:0 0 14px">'
        'One message, to an address named in <span class=mono>testRecipients</span>. '
        'There is no list behind this button, so a field that would come from '
        'a CSV column arrives as <span class=mono>[its name]</span>. '
        'It runs every check a real send runs: the domain&rsquo;s records, the '
        'window, the caps, the cooldown and the opt-out list, and it counts '
        'against today&rsquo;s allowance.</p>'
        '<form method=post action=/send-test>'
        '<div style="display:flex;gap:14px;align-items:flex-end;flex-wrap:wrap;'
        'margin-bottom:14px">'
        f'<div><label class=lbl for=f-s>From</label>'
        f'<select id=f-s name=sender>{sel_s}</select></div>'
        f'<div><label class=lbl for=f-r>To</label>'
        f'<select id=f-r name=to>{sel_r}</select></div>'
        '<button class="btn pri" type=submit>Send one</button></div></form>'
        + preview + '</div>'
        '<div class=card><div class=ch><h2>Queue</h2></div>' +
        todo("not built", "Nothing is scheduled",
             "The Mon-to-Thu scheduler and the spread-out pacing are designed "
             "but not written. Every send today is one you press.") +
        '</div>')


def lists_view(results: str = "", note: str = "") -> str:
    msg = f'<div class="note">{E(note)}</div>' if note else ""
    return (
        f'{msg}'
        '<div class=card><div class=ch><h2>Check a list</h2></div>'
        '<p style="font-size:12.5px;color:var(--soft);margin:0 0 14px">'
        'Upload a CSV. It finds the email column, tidies the addresses, and '
        'asks DNS which domains can actually receive mail. '
        '<b>Nothing is saved and nothing is sent.</b></p>'
        '<form method=post action=/upload enctype="multipart/form-data">'
        '<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">'
        '<input type=file name=file accept=".csv,text/csv,text/plain" required>'
        '<button class="btn pri" type=submit>Check it</button></div></form></div>'
        f'{results}'
        '<div class=card><div class=ch><h2>Saved lists</h2></div>' +
        todo("not built", "A checked list is thrown away",
             "Keeping a list, sending through it over days and picking up where "
             "it stopped needs its own tables in the ledger. That is the next "
             "substantial piece.") + '</div>')


def messages_view(ids: dict, msgs: dict) -> str:
    if not msgs:
        return ('<div class=card><div class=ch><h2>Messages</h2></div>' +
                todo("not loaded", "No message files were read",
                     "They live in sender/messages/, one .txt each.") + '</div>')
    used = {}
    for name, who in ids.items():
        used.setdefault(getattr(who, "message", ""), []).append(who.domain)

    rows = ""
    for name, m in sorted(msgs.items()):
        where = used.get(name, [])
        tag = ('<span class="pill p-ac">' + E(", ".join(sorted(where)))
               + '</span>') if where else '<span class="pill p-id">not in use</span>'
        need = ", ".join("{{" + f + "}}" for f in m.required) or "&mdash;"
        opt = ", ".join("{{" + f + "}}" for f in sorted(m.optional)) or "&mdash;"
        rows += (f'<tr><td class=mono>{E(name)}</td>'
                 f'<td class=dim>{E(m.subject)}</td><td>{tag}</td>'
                 f'<td class="mono dim">{need}</td>'
                 f'<td class="mono dim">{opt}</td></tr>')

    cards = ""
    for name, m in sorted(msgs.items()):
        cards += (f'<div class=card><div class=ch>'
                  f'<h2 class=mono>{E(name)}.txt</h2></div>'
                  f'<div class=env><div class=bd>Subject: {E(m.subject)}\n\n'
                  f'{E(m.text)}</div></div></div>')

    return ('<div class=card><div class=ch><h2>Message files</h2>'
            '<span class=scopetag style="margin-left:auto">'
            'sender/messages/</span></div>'
            '<div class=tbl><table><thead><tr><th>File</th><th>Subject</th>'
            '<th>Used by</th><th>Needs a column</th><th>Has a fallback</th>'
            '</tr></thead><tbody>' + rows + '</tbody></table></div>'
            '<div class="note" style="margin-top:13px">A field under '
            '<b>needs a column</b> must be present and non-empty in the CSV '
            'row, or that one message is not sent and says which field was '
            'missing. Write <span class=mono>{{name|there}}</span> where an '
            'empty cell is acceptable.</div></div>'
            '<div class="note warn">Follow-ups are not built. Each domain '
            'sends one message; a second touch five working days later needs '
            'the inbox reader first, so that a reply can cancel it.</div>'
            + cards)


def suppressed_view(ledger, note: str = "", note_kind: str = "ok") -> str:
    """Everyone who will never be written to again, and a way back.

    This was the Inbox tab, which told you for weeks that nobody was
    reading the bounces and that this was the biggest gap. That stopped
    being true the day it was decided that the mailbox is read by a
    person, not by this. A tab arguing for a thing we chose not to do
    is worse than no tab.

    What it does instead is the thing that WAS missing: the bounce
    paste box is a one-way door, and a single mistyped address would
    quietly drop a real vendor from every list for ever with nothing to
    show for it. Now you can see the list and take one back.
    """
    msg = f'<div class="note {note_kind}">{E(note)}</div>' if note else ""
    try:
        rows = ledger.list_suppressed() if ledger else []
    except Exception as exc:                                   # noqa: BLE001
        print(f"list_suppressed failed: {exc!r}", flush=True)
        rows = []

    if rows:
        body = ""
        for r in rows:
            when = (r["added_at"] or "")[:10]
            why = r["reason"] or "—"
            body += (
                f'<div class=domrow>'
                f'<span class=dmeta><span class=dnm>{E(r["address"])}</span>'
                f'<span class=dsub>{E(why)} &middot; {E(when)}</span></span>'
                f'<form method=post action="/unsuppress" style="margin:0">'
                f'<input type=hidden name=address value="{E(r["address"])}">'
                f'<button class="btn ghost" type=submit>Remove</button>'
                f'</form></div>')
        listing = (f'<div class=card><div class=ch><h2>'
                   f'{len(rows)} address{"" if len(rows) == 1 else "es"} '
                   f'will never be written to again</h2></div>'
                   f'<div class=hint style="margin:0 0 10px">Taking one off '
                   f'puts it back in the queue for any list it is on. An '
                   f'address that genuinely bounced should stay here.</div>'
                   f'<div class=domlist>{body}</div></div>')
    else:
        listing = ('<div class=card><div class=ch><h2>Nobody is '
                   'suppressed</h2></div><div class=hint>Addresses you '
                   'record below, and anyone who opts out, appear here.'
                   '</div></div>')

    return f"""
<div class=card>
  <div class=ch><h2>Suppressed</h2></div>
  {msg}
  <div class=hint style="margin:0 0 12px">
    Nothing reads your mailbox &mdash; replies and bounces are yours to
    read. When you see one bounce, paste it here: it is suppressed at
    once, so nothing writes to it again, and it starts counting towards
    the bounce rate on the dashboard.
  </div>
  <form method=post action="/bounces" class=proxyform>
    <label for=bouncebox2>Addresses that bounced (one per line, or
      commas)</label>
    <textarea id=bouncebox2 name=addresses rows=4 spellcheck=false
      placeholder="someone@example.com&#10;another@example.com"></textarea>
    <div class=prow>
      <button class=btn type=submit>Record these as bounced</button>
    </div>
  </form>
</div>
{listing}"""


def activity_view(ledger, scope: str = "") -> str:
    rows = ledger.recent(40, sender=scope or None)
    if not rows:
        return ('<div class=card><div class=ch><h2>Activity</h2></div>' +
                todo("empty", "The ledger is empty",
                     "Every send, and every refusal, is written here and never "
                     "deleted.") + '</div>')
    body = ""
    tests = 0
    for r in rows:
        cls = {"sent": "p-ok", "failed": "p-no"}.get(r["status"], "p-hm")
        # A copy to your own address and a message to a stranger are not
        # the same event. Showing them identically is what made eight
        # test copies read as a Friday send to the list.
        is_test = r.get("kind") == "test"
        tests += 1 if is_test else 0
        kind = ('<span class="pill p-hm">test copy</span>' if is_test
                else '<span class=dim>to the list</span>')
        body += (f'<tr{" class=testrow" if is_test else ""}>'
                 f'<td class=dim>{E(r["at"][:19].replace("T"," "))}</td>'
                 f'<td class=mono>{E(r["recipient"])}</td>'
                 f'<td class=dim>{E(r["sender"])}</td>'
                 f'<td>{kind}</td>'
                 f'<td><span class="pill {cls}">{E(r["status"])}</span></td>'
                 f'<td class=dim>{E((r["error"] or r["message_id"])[:70])}</td>'
                 '</tr>')
    note = ""
    if tests:
        note = (f'<p class=hint style="margin:0 0 12px">{tests} of these '
                f'{"is a test copy" if tests == 1 else "are test copies"} to '
                'an address in <span class=mono>testRecipients</span> — your '
                'own inbox, not the list. They count against the daily '
                'allowance because they are real messages through the '
                'provider, but nobody else received them.</p>')
    return (f'<div class=card><div class=ch><h2>Everything that happened</h2>'
            f'<span class=scopetag style="margin-left:auto">{len(rows)} newest</span>'
            f'</div>{note}<div class=tbl><table><thead><tr><th>When (UTC)</th>'
            f'<th>To</th><th>From</th><th>Kind</th><th>Result</th>'
            f'<th>Detail</th></tr></thead>'
            f'<tbody>{body}</tbody></table></div></div>')


def settings_view(ledger, ids: dict, gate, smtp: dict) -> str:
    rows = ""
    for name, who in sorted(ids.items()):
        try:
            c = gate.check(who.domain)
            cells = "".join(
                f'<td><span class="pill {"p-ok" if v else "p-no"}">'
                f'{"ok" if v else "missing"}</span></td>'
                for v in (c.mx, c.spf, c.dkim, c.dmarc))
            state = ('<span class="pill p-ok">ready</span>' if c.ready
                     else '<span class="pill p-no">cannot send</span>')
        except Exception as exc:                               # noqa: BLE001
            cells = '<td colspan=4 class=dim>' + E(str(exc)[:60]) + '</td>'
            state = '<span class="pill p-hm">unknown</span>'
        rows += (f'<tr><td class=mono>{E(who.domain)}</td>'
                 f'<td class="mono dim">{E(who.address)}</td>{cells}'
                 f'<td>{state}</td></tr>')
    cfg = ledger.cfg
    days = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun"}
    daypills = "".join(
        f'<span class="pill {"p-ac" if d in cfg["sendDays"] else "p-id"}">'
        f'{days[d]}</span> ' for d in range(1, 8))
    return (
        '<div class=card><div class=ch><h2>Domains</h2></div>'
        '<div class=tbl><table><thead><tr><th>Domain</th><th>From</th><th>MX</th>'
        '<th>SPF</th><th>DKIM</th><th>DMARC</th><th>State</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></div>'
        '<div class="note" style="margin-top:13px">Adding, retiring or deleting '
        'a domain is an edit to <span class=mono>sender.json</span> and a push. '
        'Doing it from this screen is not built.</div></div>'

        '<div class=grid2>'
        '<div class=card><div class=ch><h2>Limits</h2></div><div class=ringkeys '
        'style="grid-template-columns:1fr;gap:8px">'
        f'<div>Across every domain, a day<b>{cfg["globalDailyCap"]}</b></div>'
        f'<div>Provider ceiling<b>{cfg["providerDailyLimit"]}</b></div>'
        f'<div>Same address again, not before<b>{cfg["cooldownDays"]} days</b></div>'
        f'<div>Mode<b>{E(cfg["mode"])}</b></div>'
        f'<div>Reachable addresses<b>{len(cfg["testRecipients"])}</b></div>'
        '</div>'
        '<div class="note warn" style="margin-top:13px">Warm-up and the automatic '
        'pause at 5% bounces are not built. Nothing raises or lowers a cap on '
        'its own.</div></div>'

        '<div class=card><div class=ch><h2>Schedule</h2></div>'
        f'<div class=ringkeys style="grid-template-columns:1fr;gap:8px">'
        f'<div>Timezone<b>{E(cfg["timezone"])}</b></div>'
        f'<div>Window<b>{E(cfg["windowStart"])}&ndash;{E(cfg["windowEnd"])}</b></div>'
        f'<div>SMTP<b class=mono>{E(smtp.get("host",""))}:'
        f'{smtp.get("port","")}</b></div></div>'
        f'<div style="margin-top:12px">{daypills}</div>'
        '<div class="note" style="margin-top:13px">Spreading sends across the '
        'window, 12 minutes apart, arrives with the scheduler.</div></div></div>')


# ── the document ─────────────────────────────────────────────────────

BOUNCE_WORDS = {
    "quiet": ("not enough sent to judge yet",
              "Under thirty sends is an anecdote, not a rate."),
    "ok":    ("healthy", "Under 2% is where you want to be."),
    "watch": ("worth watching",
              "Over 2%. Clean the list before it climbs."),
    "stop":  ("STOP AND CLEAN THE LIST",
              "Over 5%. This is the level that burns a sending domain."),
}
BOUNCE_COLOUR = {"quiet": "var(--faint)", "ok": "var(--c-send)",
                 "watch": "var(--warn)", "stop": "var(--bad)"}


def where_card(where) -> str:
    """The address this copy would send from, and whether that is fine.

    The point of it: you should not have to remember a rule about
    which machine is safe to send from. Run it anywhere — a laptop, a
    Pi, a rented box, the server — and the page tells you what the
    world will see and what the lists make of it.
    """
    got, checked = where if where else (None, 0)
    if not got:
        return """
<div class=card>
  <div class=ch><h2>Sending from</h2></div>
  <div class=hint style="margin:0 0 11px">
    Mail leaves from whatever address <b>this machine</b> has, and that
    address goes into the Received header of everything you send. It
    has not been looked up yet.
  </div>
  <form method=post action="/where" style="margin:0">
    <button class=btn type=submit>Check now</button>
  </form>
</div>"""

    colour = "var(--c-send)" if got.get("ok") else "var(--bad)"
    if got.get("homeish"):
        colour = "var(--warn)"
    when = (datetime.fromtimestamp(checked, timezone.utc)
            .strftime("%d %b %H:%M UTC") if checked else "just now")
    name = got.get("name") or "no reverse name"
    bits = ""
    for row in got.get("lists", []):
        mark = {"listed": "LISTED", "clean": "clean",
                "no answer": "no answer"}.get(row["state"], row["state"])
        tone = ("var(--bad)" if row["state"] == "listed"
                else "var(--faint)" if row["state"] == "no answer"
                else "var(--c-send)")
        bits += (f'<span class=dsub style="color:{tone}">'
                 f'{E(row["list"])} {E(mark)}</span>&#160;&#160;')

    body = (f'<div class=domrow><span class=dmeta>'
            f'<span class=dnm>{E(got.get("ip") or "unknown")}</span>'
            f'<span class=dsub>{E(name)}</span></span></div>'
            f'<div style="margin:8px 0 2px">{bits}</div>'
            if got.get("ip") else
            f'<div class="note bad">{E(got.get("error") or "unknown")}</div>')

    return f"""
<div class=card>
  <div class=ch><h2>Sending from</h2></div>
  {body}
  <div class=flagline style="margin-top:10px">
    <span class=dotx style="background:{colour}"></span>
    <span><b>{E(got.get("verdict") or "")}</b></span>
  </div>
  <div class=hint style="margin-top:9px">
    Whatever machine this is running on, this is the address that lands
    in your Received headers. Checked {E(when)}.
  </div>
  <form method=post action="/where" style="margin-top:9px">
    <button class="btn ghost" type=submit>Check again</button>
  </form>
</div>"""


def bounce_card(ledger, ids: dict, now: datetime, note: str = "",
                note_kind: str = "ok") -> str:
    """What is known to have bounced, per domain, and a box to add more.

    Nothing reads the mailbox — that is settled and deliberate. So this
    figure is a FLOOR, not a total: it knows what the provider refused
    while we were connected, plus whatever has been pasted in below.
    The card says so in those words, because a floor presented as a
    rate is worse than no number at all.
    """
    if not ids:
        return ""
    msg = f'<div class="note {note_kind}">{E(note)}</div>' if note else ""
    rows = ""
    for name in sorted(ids):
        who = ids[name]
        try:
            r = ledger.bounce_rate(name, now)
        except Exception as exc:                           # noqa: BLE001
            print(f"bounce_rate({name}) failed: {exc!r}", flush=True)
            continue
        word, why = BOUNCE_WORDS[r["band"]]
        colour = BOUNCE_COLOUR[r["band"]]
        figure = ("&mdash;" if r["band"] == "quiet"
                  else f'{r["pct"]}%')
        rows += (
            f'<div class=domrow>'
            f'<span class=dmeta><b>{E(who.domain)}</b>'
            f'<em>{r["bad"]} of {r["attempted"]} in the last '
            f'{r["days"]} days &middot; {r["refused"]} refused, '
            f'{r["bounced"]} pasted in'
            + (f' &middot; <b>{r["our_fault"]} failed for our own '
               f'reasons</b> (not counted)' if r.get("our_fault") else '')
            + f'</em></span>'
            f'<span class=dnm style="color:{colour};font-weight:700">'
            f'{figure}</span>'
            f'<span class=dsub style="color:{colour}">{E(word)}</span>'
            f'</div>'
            f'<div class=hint style="margin:-4px 0 12px">{E(why)}</div>')

    return f"""
<div class=card>
  <div class=ch><h2>Bounce rate</h2></div>
  {msg}
  <div class=hint style="margin:0 0 12px">
    Nothing here reads your mailbox &mdash; you handle replies yourself.
    So this is a <b>floor, not a total</b>: it counts what the provider
    refused mid-connection, plus whatever you paste in below. The real
    figure can only be higher.
    <br><br>
    A send that failed because <b>our</b> proxy died, or the provider
    was briefly busy, or the message would not build, is
    <b>not</b> counted here. Those are our problems, not the
    recipient&rsquo;s, and counting them would point at the list when
    the list was fine. They are shown separately instead.
  </div>
  {rows}
  <form method=post action="/bounces" class=proxyform>
    <label for=bouncebox>Addresses that bounced (one per line, or
      commas)</label>
    <textarea id=bouncebox name=addresses rows=4 spellcheck=false
      placeholder="someone@example.com&#10;another@example.com"></textarea>
    <div class=prow>
      <button class=btn type=submit>Record these as bounced</button>
    </div>
  </form>
  <div class=hint style="margin-top:9px">
    They are suppressed at once, so nothing writes to them again, and
    they start counting towards the figure above.
  </div>
</div>"""


def network_view(ledger, ids: dict, smtp: dict, now: datetime) -> str:
    """One SOCKS5 proxy per sending domain, and proof it works.

    The only thing a proxy changes about a message is the address the
    submission server writes into its Received header. That one line is
    worth caring about — Spamhaus's PBL lists home and dynamic
    connections, and a PBL hit anywhere in the Received chain scores
    +3.558 against a spam threshold of 5.0 — so a domain sending from a
    residential line can lose two thirds of its margin before anyone
    reads the message.

    What this page deliberately does NOT do is make rotation easy. One
    clean address per domain, left alone, is the win. A mailbox signing
    in from a rotating set of countries is the signature of a stolen
    password, and the likely result is a suspended mailbox.
    """
    if not ids:
        return ('<div class=card><div class=ch><h2>Network</h2></div>'
                '<div class=note>No sending domains are configured.</div>'
                '</div>')

    rows = []
    for name in sorted(ids):
        who = ids[name]
        try:
            saved = ledger.proxy_summary(name) if ledger else None
        except Exception as exc:                           # noqa: BLE001
            saved = None
            print(f"proxy_summary({name}) failed: {exc!r}", flush=True)

        if not saved:
            state = ('<span class=flagline><span class=dotx '
                     'style="background:var(--faint)"></span>'
                     'sends direct &mdash; no proxy</span>')
            detail = ('<div class=dsub>Mail from this domain leaves on this '
                      'machine&rsquo;s own address.</div>')
            value = ""
        else:
            value = f'{E(saved["host"])}:{saved["port"]}'
            if saved.get("has_secret"):
                value += f':{E(saved["username"])}:'
            tested = saved.get("tested_ts") or 0
            if not tested:
                colour, word = "var(--warn)", "saved, not tested yet"
            elif saved.get("tested_ok"):
                colour, word = "var(--c-send)", "tested and working"
            else:
                colour, word = "var(--bad)", "tested and NOT working"
            state = (f'<span class=flagline><span class=dotx '
                     f'style="background:{colour}"></span>{E(word)}</span>')
            bits = []
            if saved.get("exit_ip"):
                bits.append(f'exit address <b>{E(saved["exit_ip"])}</b>')
            if saved.get("note"):
                bits.append(E(saved["note"]))
            if tested:
                when = datetime.fromtimestamp(tested, timezone.utc)
                bits.append("checked " + when.strftime("%d %b %H:%M UTC"))
            detail = (f'<div class=dsub>{" &middot; ".join(bits)}</div>'
                      if bits else "")

        # The password is never sent back to the page, so the box shows
        # host:port:user: and the password is typed again to change it.
        # Fiddly on purpose: a page that is handed the real value will
        # print it sooner or later.
        rows.append(f"""
<div class=card>
  <div class=ch><h2>{E(who.domain)}</h2>{state}</div>
  {detail}
  <form method=post action="/proxy" class=proxyform>
    <input type=hidden name=sender value="{E(name)}">
    <label for="px-{E(name)}">SOCKS5 proxy</label>
    <input id="px-{E(name)}" name=proxy spellcheck=false
      autocomplete=off placeholder="host:port  or  host:port:user:password"
      value="{value}">
    <div class=prow>
      <button class="btn ghost" type=submit name=do value=test>Test it</button>
      <button class=btn type=submit name=do value=save>Save</button>
      <button class="btn ghost" type=submit name=do value=clear
        title="Go back to sending direct">Remove</button>
    </div>
  </form>
</div>""")

    where = f'{E(smtp.get("host", "?"))}:{smtp.get("port", "?")}'
    head = f"""
<div class=card>
  <div class=ch><h2>Network</h2></div>
  <div class=dsub>
    A proxy changes one thing: the address
    <b>{where}</b> writes into the Received header of every message
    this domain sends. That matters if this machine is on a home or
    dynamic line, because those are listed on Spamhaus&rsquo;s PBL and
    a hit there scores +3.558 against a spam threshold of 5.0.
    <br><br>
    <b>Testing</b> opens the proxy, reads back the address the world
    sees, checks that address against Spamhaus, SpamCop and Barracuda,
    and then reaches {where} through it and reads the mail
    server&rsquo;s greeting. Nothing is sent. Most proxy operators
    block port 587, so this is the check that matters.
    <br><br>
    If a proxy stops working mid-run, that domain <b>pauses</b>. It is
    never retried on the direct route &mdash; the address in the header
    is the whole point.
    <br><br>
    Set one proxy per domain and leave it there. Rotating them is the
    pattern a provider reads as a stolen password.
  </div>
</div>"""
    return head + "".join(rows)


def page(*, title: str, ok: bool, headline: str, detail: str, ledger, ids: dict,
         gate, smtp: dict, now: datetime, msgs: dict | None = None,
         active: str = "dash", send_note: str = "", list_note: str = "",
         results: str = "", compose: dict | None = None,
         funnel_rows=None, scope: str = "",
         bounce_note: str = "", note_kind: str = "ok", where=None,
         local: bool = False) -> str:
    msgs = msgs or {}
    compose = compose or {}
    scope = scope if scope in (ids or {}) else ""
    if ledger is None:
        body = (f'<div class=card><div class=ch><h2>{E(headline)}</h2></div>'
                f'<div class="note bad">{E(detail)}</div></div>')
        views = f'<section class="view on" id=dash>{body}</section>'
        side = '<aside class=side></aside>'
    else:
        alert = ""
        if not ok:
            alert = (f'<div class="note bad"><b>{E(headline)}</b> {E(detail)}</div>')
        views = (
            f'<section class="view{" on" if active=="dash" else ""}" id=dash>'
            f'{alert}{dashboard(ledger, ids, gate, now)}'
            f'{where_card(where)}'
            f'{bounce_card(ledger, ids, now, bounce_note, note_kind)}'
            f'</section>'
            f'<section class="view{" on" if active=="lists" else ""}" id=lists>'
            f'{composeui.lists_view(ledger, funnel_rows, list_note, now)}'
            f'</section>'
            f'<section class="view{" on" if active=="messages" else ""}"'
            f' id=messages>'
            f'{composeui.compose_view(ledger, ids, now, scope=scope, **compose)}'
            f'</section>'
            f'<section class="view{" on" if active=="suppressed" else ""}"'
            f' id=suppressed>{suppressed_view(ledger, bounce_note, note_kind)}'
            f'</section>'
            f'<section class="view{" on" if active=="activity" else ""}" id=activity>'
            f'{activity_view(ledger, scope)}</section>'
            f'<section class="view{" on" if active=="network" else ""}"'
            f' id=network>'
            f'{network_view(ledger, ids, smtp, now)}</section>'
            f'<section class="view" id=settings>'
            f'{settings_view(ledger, ids, gate, smtp)}</section>')
        side = sidebar(ledger, ids, gate, now, active, scope)

    # Built without backslashes inside the f-string: that is a syntax error
    # on Python before 3.12, and this file has to parse wherever it is read.
    # The ribbon was hardcoded to say sending was limited to
    # testRecipients. In live mode that is a reassurance that is not
    # true, on the one page that can mail strangers — so it reads the
    # actual setting now.
    mode = (ledger.cfg.get("mode") if ledger else "") or "?"
    # Two copies of this app that look identical are how someone arms a
    # run on the wrong one. The local copy says so, first thing.
    here = "On this machine, not the server. " if local else ""
    if mode == "test":
        # No ribbon in test mode. It said the same thing every hour of
        # every day, which is how a banner stops being read — and
        # Compose says it again at the moment it matters. The sidebar
        # carries the mode quietly instead.
        #
        # LIVE keeps its ribbon below, and always will: "this reaches
        # real strangers" is the one state that must never be quiet.
        ribbon_cls = ""
        ribbon = here.strip()
    elif mode == "live":
        ribbon_cls = "r-live"
        ribbon = (here + "LIVE. Armed runs go to real addresses on "
                  "your lists. Test copies still go only to "
                  "testRecipients.")
    else:
        ribbon_cls = "r-test"
        ribbon = "Sending rules are not loaded, so nothing will send."

    # Which domain you are in, on every tab, with a way out of it.
    if scope and scope in ids:
        who = ids[scope]
        chip = (f'<a class=inscope href="/?tab={E(active)}&domain=" '
                f'title="Show all domains again">'
                f'<span class=dotx style="background:var(--c-send)"></span>'
                f'in <b>{E(who.domain)}</b>'
                f'<span class=clear>&times;</span></a>')
    else:
        chip = ('<a class=inscope href="/?tab=settings">'
                '<span class=dotx style="background:var(--faint)"></span>'
                f'all <b>{len(ids)}</b> domains</a>' if ids else "")
    ribbon_html = ('<div class="ribbon ' + ribbon_cls + '">'
                   + ribbon + "</div>") if ribbon else ""
    CUR = ' aria-current="page"'
    topnav = "".join(
        "<button" + (CUR if k == active else "")
        + " onclick=\"go('" + k + "')\">" + E(label) + "</button>"
        for k, label in [("dash", "Dashboard"), ("messages", "Compose"),
                         ("lists", "Lists"), ("network", "Network"),
                         ("settings", "Settings")])

    return f"""<!DOCTYPE html>
<html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<meta name=robots content="noindex, nofollow">
<title>{E(title)}</title>
<script>
/* Runs before anything is painted. Without this the page renders in the
   system theme for one frame and then snaps to the saved one. */
try{{var _t=localStorage.getItem('sender-theme');
     if(_t==='dark'||_t==='light')document.documentElement.setAttribute('data-theme',_t);}}
catch(e){{}}
</script>
<link rel=preconnect href="https://fonts.googleapis.com">
<link rel=preconnect href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;500;600;700;800&display=swap" rel=stylesheet>
<style>{CSS}</style>{composeui.CSS}</head><body>
<div class=top>
  <div class=logo><span class=mk>SND</span><b>Sender</b></div>
  <nav class=topnav>{topnav}</nav>
  <div class=grow></div>
  {chip}
  <button class=iconbtn onclick="toggleTheme()" title="Light or dark"
    aria-label="Switch between light and dark">
    <svg class=t-light viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>
    <svg class=t-dark viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/></svg>
  </button>
  <div class=me><span class=av>UJ</span><b>UJ</b></div>
  <form method=post action="/logout" style="margin:0">
    <button class=iconbtn type=submit title="Sign out"
      aria-label="Sign out"><svg viewBox="0 0 24 24"><path d="M10 4H6a2 2 0
      0 0-2 2v12a2 2 0 0 0 2 2h4"/><path d="M16 17l5-5-5-5M21 12H10"/>
      </svg></button></form>
</div>
{ribbon_html}
<div class=frame>{side}<div class=panel>{views}</div></div>
<script>
function toggleTheme(){{
  var r=document.documentElement, cur=r.getAttribute('data-theme');
  if(!cur) cur = window.matchMedia
    && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark':'light';
  var next = cur==='dark' ? 'light' : 'dark';
  r.setAttribute('data-theme',next);
  try{{localStorage.setItem('sender-theme',next);}}catch(e){{}}
}}
function go(id){{
  document.querySelectorAll('.topnav button,.navitem[aria-current]')
    .forEach(function(b){{b.removeAttribute('aria-current')}});
  document.querySelectorAll('.topnav button,.navitem').forEach(function(b){{
    var o=b.getAttribute('onclick')||'';
    if(o.indexOf("go('"+id+"')")>=0) b.setAttribute('aria-current','page');}});
  document.querySelectorAll('.view').forEach(function(v){{v.classList.remove('on')}});
  var el=document.getElementById(id); if(el) el.classList.add('on');
  window.scrollTo({{top:0,behavior:'smooth'}});
}}
/* The switcher hides anything belonging to another domain, and the Send
   form is disabled until one is chosen, so a message can never leave
   without you having said which domain it leaves from. */
// The domain rows are links now. Scoping is decided by the server and
// rendered into every tab, because the old version only relabelled
// things in the browser: the numbers, the log and the compose box all
// carried on showing everything.
</script>{composeui.SCRIPT}</body></html>"""

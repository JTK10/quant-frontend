// TradeFinder-style Sector Scope workspace powered by R.Fac sector logic & exact TradeFinder 15-sector mapping.
export default `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Sector Scope | JT Radar</title><style>
:root{color-scheme:dark;--bg:#0a0f16;--panel:#101721;--panel2:#0d141e;--line:#202c3b;--text:#e5edf7;--muted:#8293a9;--green:#5ee0b3;--red:#ff8597;--accent:#7ed6ea;--amber:#fbbf24}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:13px Inter,Segoe UI,sans-serif}button,input,select{font:inherit;color:inherit}button,select,input{background:#151f2d;border:1px solid var(--line);border-radius:6px;padding:5px 7px}button{cursor:pointer}button:hover{border-color:#608397}button:focus-visible,select:focus-visible,input:focus-visible{outline:2px solid var(--accent)}a{color:var(--accent);text-decoration:none}
.app{min-height:100vh;display:flex;flex-direction:column}
.brandbar{height:38px;min-height:38px;display:flex;align-items:center;gap:10px;padding:0 14px;border-bottom:1px solid var(--line);background:var(--panel2);font-size:11px;flex-wrap:wrap}
.brand{font-weight:800;letter-spacing:2px;font-size:11px}.logo{color:var(--green);font-size:18px}
.badge{font-size:9px;letter-spacing:1.1px;padding:3px 7px;border:1px solid #355767;border-radius:4px;color:var(--accent)}
.badge.live{border-color:#236954;background:#102b24;color:var(--green)}
.muted{color:var(--muted)}.spacer{flex:1}
.viewtabs{display:inline-flex;background:#090e15;border:1px solid var(--line);border-radius:7px;padding:2px;gap:2px}
.viewtabs button{border:0;background:transparent;padding:4px 10px;font-size:11px;font-weight:600;border-radius:5px;color:var(--muted)}
.viewtabs button.active{background:#182a39;color:#fff;box-shadow:inset 0 0 0 1px #355767}
.top{padding:8px 14px;display:flex;align-items:center;gap:10px;flex-wrap:wrap;flex-shrink:0}
.eyebrow{text-transform:uppercase;letter-spacing:1.4px;font-size:9px;color:var(--accent);margin-bottom:3px}
h1{font-size:18px;margin:0;font-weight:650;letter-spacing:-.2px}
.controls{display:flex;gap:7px;align-items:center;margin-left:auto;flex-wrap:wrap}
.controls label{display:flex;gap:6px;align-items:center;font-size:10px;color:var(--muted)}
.controls select{padding:4px 6px;font-size:11px}
.marketmetric{min-width:155px;border-left:1px solid var(--line);padding-left:10px}
.marketmetric small{display:block;font-size:9px;letter-spacing:.5px}
.marketmetric strong{font-size:17px;font-weight:600;margin-right:6px;font-variant-numeric:tabular-nums}
.multiple{display:inline-block;padding:2px 5px;border-radius:4px;background:#1d303c;color:var(--accent);font-size:10px}
.baseline{display:block;font-size:9px;color:var(--muted);margin-top:2px}
.timeline{display:flex;gap:9px;align-items:center;margin:0 14px 8px;padding:4px 9px;border:1px solid var(--line);border-radius:8px;background:var(--panel);min-height:30px;flex-shrink:0}
.timeline button{padding:2px 7px}input[type=range]{flex:1;accent-color:var(--accent);padding:0}
.time{font-variant-numeric:tabular-nums;color:var(--accent);font-weight:700;font-size:11px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;min-height:0}
.towerpanel{margin:0 14px 12px;background:linear-gradient(180deg,#111b26,#0b111b);overflow:hidden}
.towerheading{display:flex;justify-content:space-between;align-items:flex-start;padding:12px 16px 6px;gap:12px;flex-wrap:wrap}
.towerheading h2{margin:0 0 4px;font-size:17px}.towerheading .muted{font-size:11px}
.top3strip{display:flex;gap:14px;flex-wrap:wrap;padding:6px 16px 8px;border-top:1px solid rgba(32,44,59,.65);border-bottom:1px solid rgba(32,44,59,.65);background:rgba(10,15,22,.45);align-items:center}
.top3group{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.top3label{font-size:9.5px;font-weight:700;letter-spacing:.8px;text-transform:uppercase;color:var(--muted)}
.top3chip{display:inline-flex;align-items:center;gap:6px;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:650;border:1px solid var(--line);background:#121c28;cursor:pointer}
.top3chip.bullchip{border-color:#215b48;background:#0e2720;color:var(--green)}
.top3chip.bearchip{border-color:#682b39;background:#2a131a;color:var(--red)}
.top3chip:hover{filter:brightness(1.15)}
.towerchart{overflow:auto;padding:4px 12px 6px}.towerchart svg{display:block;width:100%;min-width:850px;max-height:295px}
.towerbar{cursor:pointer;outline:none}.towerbar:hover rect,.towerbar:focus rect{stroke:#fff;stroke-width:2}.towerbar text{pointer-events:none}
.tf-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0 14px 10px;padding:8px 12px;background:var(--panel);border:1px solid var(--line);border-radius:10px}
.tf-toolbar input[type=text]{width:185px;padding:5px 8px;font-size:11.5px}
.tf-toolbar select{padding:4px 7px;font-size:11px}
.tf-toolbar label{display:flex;align-items:center;gap:5px;font-size:11px;color:var(--muted);cursor:pointer}
.tf-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;padding:0 14px 14px}
.tf-card{background:var(--panel);border:1px solid var(--line);border-radius:10px;display:flex;flex-direction:column;overflow:hidden;transition:border-color .15s}
.tf-card.highlight{border-color:var(--accent);box-shadow:0 0 0 1px rgba(126,214,234,.35)}
.tf-card-head{padding:9px 11px;border-bottom:1px solid var(--line);background:#121b27;display:flex;flex-direction:column;gap:5px}
.tf-card-top{display:flex;align-items:center;gap:7px}
.tf-card-title{font-weight:750;font-size:12.5px;letter-spacing:.3px;color:#fff}
.tf-score-pill{font-variant-numeric:tabular-nums;font-weight:750;font-size:12px;padding:2px 7px;border-radius:5px;margin-left:auto}
.tf-score-pill.bull{background:#12352a;color:var(--green);border:1px solid #225e4b}
.tf-score-pill.bear{background:#381721;color:var(--red);border:1px solid #6b293b}
.tf-card-meta{display:flex;align-items:center;gap:8px;font-size:10px;color:var(--muted)}
.tf-card-meta .breadth{flex:1;margin:0;height:4px}
.tf-card-body{max-height:285px;overflow:auto}
.tf-card table{width:100%;border-collapse:collapse;font-size:11px}
.tf-card th{position:sticky;top:0;background:#141e2b;color:var(--muted);font-size:9.5px;padding:5px 7px;text-align:right;font-weight:600;z-index:1}
.tf-card th:first-child,.tf-card td:first-child{text-align:left;padding-left:10px}
.tf-card td{padding:5px 7px;border-bottom:1px solid #1b2533;text-align:right;font-variant-numeric:tabular-nums}
.tf-card tbody tr:hover{background:#162230}
.sgn-pill{display:inline-flex;align-items:center;justify-content:center;width:20px;height:18px;border-radius:4px;font-size:10px;font-weight:700}
.sgn-pill.bull{background:#13382c;color:var(--green)}
.sgn-pill.bear{background:#3a1923;color:var(--red)}
.sgn-pill.neu{background:#232f3e;color:var(--muted)}
.hm-wrap{padding:0 14px 16px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.hm-sector{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px;display:flex;flex-direction:column;gap:8px}
.hm-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.hm-tiles{display:flex;flex-wrap:wrap;gap:4px}
.hm-tile{position:relative;flex:1 1 88px;min-width:78px;padding:6px 7px;border-radius:6px;display:flex;flex-direction:column;gap:2px;color:#fff;border:1px solid rgba(255,255,255,.08);transition:transform .1s,filter .1s}
.hm-tile:hover{transform:translateY(-1px);filter:brightness(1.12);border-color:#fff}
.hm-wl{position:absolute;top:4px;right:4px;padding:0 4px;line-height:15px;font-size:10px;border-radius:4px;background:rgba(10,15,22,.65);border:1px solid rgba(255,255,255,.22);color:#e5edf7}
.hm-wl:hover{background:#152536;border-color:var(--accent)}
.hm-tile b{font-size:10.5px;letter-spacing:.2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hm-tile span{font-size:10px;font-variant-numeric:tabular-nums;opacity:.92}
.hm-tile small{font-size:9px;opacity:.78;font-variant-numeric:tabular-nums}
.workspace{display:grid;grid-template-columns:235px minmax(0,1fr);gap:10px;padding:0 14px 12px;height:640px;min-height:520px;flex:none}
.view-hidden{display:none!important}
.sector-panel{display:flex;flex-direction:column}
.sectionhead{padding:9px 10px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:center}
.sectionhead h2{font-size:11px;margin:0}.sectionhead select{font-size:9px;padding:3px;max-width:122px}
.sectors{overflow:auto;padding:4px}
.sector{width:100%;text-align:left;display:block;padding:7px 8px;margin:2px 0;background:transparent;border:1px solid transparent;border-radius:7px}
.sector.selected{background:#192c38;border-color:#3d6678}
.sector-top{display:flex;align-items:center;gap:7px}
.rank{font-size:10px;color:var(--muted);width:17px}.sector-name{font-weight:650;font-size:10.5px;letter-spacing:.3px}
.bias{margin-left:auto;font-variant-numeric:tabular-nums;font-size:13px;font-weight:700}
.sector-sub{margin:4px 0 0 24px;display:flex;gap:8px;font-size:9.5px;color:var(--muted)}
.bull{color:var(--green)}.bear{color:var(--red)}
.breadth{height:3px;display:flex;overflow:hidden;border-radius:2px;margin:4px 0 0 24px;background:#263140}
.main{display:flex;flex-direction:column;gap:8px;min-height:0}
.sector-intro{padding:10px 12px;display:flex;align-items:center;gap:16px;flex-wrap:wrap;flex-shrink:0}
.sector-title{font-size:16px;font-weight:700;margin-bottom:2px}
.stat{border-left:1px solid var(--line);padding-left:14px}.stat small{color:var(--muted);font-size:9px}.stat b{display:block;font-size:17px;margin-top:2px;font-weight:600;white-space:nowrap;font-variant-numeric:tabular-nums}
.flows{display:flex;gap:6px;overflow:auto;min-height:70px;max-height:78px;padding-bottom:2px;flex-shrink:0}
.flow{flex:1;min-width:130px;text-align:left;padding:7px 9px;white-space:nowrap;background:var(--panel);border-color:var(--line);border-radius:6px}
.flow.active{border-color:#6aabb9;background:#172936}
.flow-name{font-size:10px;display:block;margin-bottom:4px}.flow-value{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.flow-count{font-size:9.5px;color:var(--muted);float:right;margin-top:4px}
.stocks{display:flex;flex-direction:column;flex:1;overflow:hidden;border-radius:8px}
.tabletools{padding:6px 9px;display:flex;align-items:center;gap:7px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.tabletools>b{font-size:10px}.tabletools input{width:140px;padding:4px 7px;font-size:11px}.tabletools select{padding:4px;font-size:10px}
.tabletools label{font-size:10px;color:var(--muted);display:flex;gap:4px;align-items:center}.tabletools input[type=checkbox]{width:auto;accent-color:var(--accent)}
.tablewrap{overflow:auto;flex:1;min-height:100px}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:11px}
th{position:sticky;top:0;background:#141e2b;color:var(--muted);text-align:right;font-size:10px;font-weight:500;padding:7px 7px;z-index:1}
th:first-child,td:first-child{text-align:left;padding-left:11px}
td{text-align:right;padding:6px 7px;border-bottom:1px solid #1d2836;font-variant-numeric:tabular-nums;line-height:1.25}
th button{padding:0;background:transparent;border:0;font-size:inherit;color:inherit}
tbody tr:hover{background:#16212e}
.symbol{font-size:11.5px;font-weight:700}.sub{font-size:9px;color:var(--muted);margin-top:2px}
.rf-pill{display:inline-block;min-width:38px;text-align:center;padding:2px 5px;border-radius:5px;font-weight:700;background:rgba(126,214,234,.14);color:#8ee5f8}
.rf-pill.boost{background:rgba(34,211,238,.22);color:#22d3ee}.rf-pill.hot{background:rgba(245,158,11,.22);color:#fcd34d}
.stale{font-size:8.5px;padding:1px 4px;border-radius:3px;background:rgba(251,191,36,.18);color:var(--amber);margin-left:4px;font-weight:700}
.pill{font-size:9px;padding:2px 4px;border-radius:4px;display:inline-block;background:#263341;color:#a7b6ca}.pill.yes{background:#17392f;color:var(--green)}.pill.no{background:#352531;color:var(--red)}
.actions{display:flex;gap:4px;justify-content:flex-end}.icon{padding:2px 5px;color:var(--accent);border:1px solid var(--line);border-radius:4px;font-size:9.5px}
.foot{padding:6px 10px;display:flex;justify-content:space-between;color:var(--muted);font-size:9.5px;border-top:1px solid var(--line)}
.bottom{padding:10px 16px;display:flex;justify-content:space-between;color:var(--muted);font-size:9.5px;flex-wrap:wrap;gap:8px}
.empty{text-align:center;padding:28px;color:var(--muted)}
.help{position:fixed;inset:0;background:#000a;z-index:4;display:grid;place-items:center}.help[hidden]{display:none}
.dialog{max-width:650px;margin:20px;padding:24px;background:var(--panel);border:1px solid var(--line);border-radius:12px;line-height:1.65}.dialog h2{margin-top:0}
@media(max-width:1180px){.tf-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:900px){.tf-grid,.hm-wrap{grid-template-columns:1fr}.workspace{display:block;height:auto}.sector-panel{max-height:200px;margin-bottom:10px}.sectors{display:grid;grid-template-columns:1fr 1fr}.main{min-height:560px}.tablewrap{max-height:60vh}}
</style></head><body><div class="app">
<header class="brandbar"><span class="logo">↗↘</span><span class="brand">JT RADAR</span><span class="muted">/</span><span>Sector Scope</span><div class="viewtabs" id="viewTabs"><button class="active" data-view="scope">Sector Scope</button><button data-view="heatmap">Heatmap</button><button data-view="deep">Deep Dive</button></div><span class="spacer"></span><span class="badge">15 SECTORS · R.FAC</span><a class="badge" href="/charts" target="_top">Charts Watchlist ↗</a><a class="badge" href="/intraday-boost" target="_top">Intraday Boost ↗</a><button id="help">How to read</button></header>
<div class="top"><div><div class="eyebrow">Sector Scope · R.Fac</div><h1>Daily Sector Score &amp; Live Constituent Flow</h1></div><div class="controls"><label>Session <input type="date" id="date"></label><label>Snapshot <select id="cut"></select></label><div class="marketmetric" id="marketBull"></div><div class="marketmetric" id="marketBear"></div></div></div>
<div id="feedStatus" role="status" style="padding:0 14px 4px;color:#8293a9;font-size:10px"></div>
<div class="timeline"><span class="muted">09:15</span><input id="slider" aria-label="Replay snapshot" type="range" min="0" max="74"><span class="muted">15:25</span><span id="clock" class="time">10:00 IST</span><button id="prev" aria-label="Previous snapshot">‹</button><button id="next" aria-label="Next snapshot">›</button><button id="latest">Latest / live</button></div>
<section class="towerpanel panel"><div class="towerheading"><div><div class="eyebrow">01 / DAILY SECTOR SCORE</div><h2>Daily Sector Score</h2><span class="muted">Green = Bullish leadership (+) · Red = Bearish leadership (−) · Click any bar or Top-3 chip to jump to its stocks</span></div><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><label style="font-size:10.5px;color:var(--muted);display:flex;align-items:center;gap:5px;cursor:pointer"><input type="checkbox" id="includeIndices" checked>Include NIFTY 50 / MID SELECT / SENSEX</label><span class="badge" id="towerStamp"></span></div></div><div class="top3strip" id="top3Strip"></div><div id="towerChart" class="towerchart"></div></section>
<section id="tfScopeSection"><div class="tf-toolbar"><b style="font-size:10.5px;letter-spacing:.7px;color:var(--accent)">02 / SECTOR SCOPE CARDS</b><input type="text" id="tfSearch" aria-label="Find stock across sectors" placeholder="Find stock across all sectors…"><select id="tfSide" aria-label="Card direction filter"><option value="ALL">All SGN (Bull + Bear)</option><option value="BULL">Bullish Only ▲</option><option value="BEAR">Bearish Only ▼</option></select><select id="tfCardSort" aria-label="Card stock sort"><option value="rfac">Sort Stocks: R.Fac ↓</option><option value="move_pct">Sort Stocks: |Move %| ↓</option><option value="oi_bias">Sort Stocks: OI Bias ↓</option></select><label><input type="checkbox" id="tfHideStale">Fresh only</label><span class="spacer"></span><span class="muted" id="tfScopeMeta" style="font-size:10.5px"></span></div><div class="tf-grid" id="tfGrid"></div></section>
<section id="tfHeatmapSection" class="view-hidden"><div class="hm-wrap" id="tfHeatmap"></div></section>
<div class="workspace view-hidden" id="detailWorkspace">
<aside class="panel sector-panel"><div class="sectionhead"><h2>02 / SECTORS</h2><select id="sectorSort" aria-label="Sector ranking"><option value="score">Sector Score ↓</option><option value="abs">Abs Score ↓</option><option value="net">Net R.Fac ↓</option><option value="avg">Avg R.Fac ↓</option><option value="boost">Boosted ≥1.5 ↓</option><option value="bull">Bull count ↓</option><option value="bear">Bear count ↓</option><option value="name">A → Z</option></select></div><div class="sectors" id="sectors"></div></aside>
<main class="main"><div class="panel sector-intro" id="intro"></div><div class="flows" id="flows"></div><section class="panel stocks"><div class="tabletools"><b>04 / STOCK CHECK</b><input id="search" aria-label="Find stock" placeholder="Find a stock…"><select id="side" aria-label="Direction"><option value="ALL">All directions</option><option>BULL</option><option>BEAR</option></select><label><input type="checkbox" id="hideStale">Fresh only (hide stale)</label><span class="spacer"></span><button id="export">Export view ↓</button></div><div class="tablewrap"><table><thead><tr><th>Stock / SGN</th><th><button data-sort="rfac">R.Fac ↕</button></th><th><button data-sort="curr_rfac">Curr ↕</button></th><th><button data-sort="move_pct">Move % ↕</button></th><th><button data-sort="oi_bias">OI bias ↕</button></th><th>CE / PE %</th><th>PDH / PDL</th><th>Watchlist</th><th>Open</th></tr></thead><tbody id="stocks"></tbody></table></div><div class="foot"><span id="rowcount"></span><span>+ adds to the shared Charts watchlist</span></div></section></main>
</div>
<footer class="bottom"><span id="coverage"></span><span>JT Radar · Intraday Sector Scope</span></footer>
</div>
<div class="help" id="modal" hidden><article class="dialog"><h2>Sector Scope</h2><p><b>Three Views:</b> <b>Sector Scope</b> shows the Daily Sector Score chart, Top-3 Bull/Bear highlights, and all sector cards side-by-side (SYMBOL, %, R.FAC, SGN). <b>Heatmap</b> renders a color-coded sector treemap. <b>Deep Dive</b> opens the full OI Bias, CE/PE %, PDH/PDL, and CSV export workspace.</p><p>Click any stock symbol to open its 5-minute TradingCharts view, or click <b>+</b> to add it directly to your shared Charts watchlist.</p><button id="closeHelp">Got it</button></article></div>
<script>
/*__PAYLOAD__*/
const $=id=>document.getElementById(id),esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const INDEX_SECTORS=new Set(['NIFTY 50','NIFTY MID SELECT','SENSEX']);
let date=META.date,cut='',liveCut='',sector='PSU BANK',bucket='ALL',view='scope',data={},historical={},rows=[],visible=[],sort='rfac',desc=true,request=0;const cache=new Map();let controller=null,liveCtrl=null,live=true,timer=null,liveTimer=null,lastFetch=0,lastLiveFetch=0,watchlist=new Set();
window.addEventListener('message',e=>{if(e.origin!==location.origin||e.source!==parent||e.data?.type!=='SECTOR_WATCHLIST')return;watchlist=new Set(e.data.symbols||[]);if(cut)render();});
const num=v=>v===''||v==null?null:Number.isFinite(Number(v))?Number(v):null;
const fmt=(v,sign=false)=>num(v)===null?'—':(sign&&Number(v)>0?'+':'')+Number(v).toFixed(2);
const avgKey=(arr,key)=>{let a=arr.map(r=>num(r[key])).filter(v=>v!==null);return a.length?a.reduce((a,b)=>a+b,0)/a.length:null};
const top5Score=arr=>{let a=arr.filter(r=>num(r.rfac)!==null&&num(r.move_pct)!==null).sort((x,y)=>(num(y.rfac)-num(x.rfac))||(Math.abs(num(y.move_pct))-Math.abs(num(x.move_pct)))||String(x.symbol||'').localeCompare(String(y.symbol||'')));return a.length?a.slice(0,5).reduce((s,r)=>s+num(r.move_pct)*num(r.rfac),0)/10:null};
function pill(status,time=''){let yes=status==='YES',no=status==='NO';return '<span class="pill '+(yes?'yes':no?'no':'')+'">'+(yes?'BROKEN':no?'NOT BROKEN':'UNAVAILABLE')+'</span>'+(time?'<div class="sub">'+esc(time.slice(-8,-3)||time)+'</div>':'')}
function hm(value){if(!value)return '';return value.includes(' ')?value.split(' ')[1].slice(0,5):value.slice(0,5)}
function heatColor(mv){const v=num(mv);if(v===null)return '#1c2633';if(v>=3)return '#0f7a53';if(v>=1.5)return '#156146';if(v>=0.4)return '#184738';if(v>-0.4)return '#222f3e';if(v>-1.5)return '#582230';if(v>-3)return '#7a2438';return '#9d243f';}
function activeSectorNames(){const inc=$('includeIndices')?.checked!==false;return Object.keys(MEMBERS).filter(sec=>inc||!INDEX_SECTORS.has(sec));}
function setView(next){
 view=next;
 $('tfScopeSection')?.classList?.toggle('view-hidden',view!=='scope');
 $('tfHeatmapSection')?.classList?.toggle('view-hidden',view!=='heatmap');
 $('detailWorkspace')?.classList?.toggle('view-hidden',view!=='deep');
 if($('viewTabs')?.querySelectorAll){for(const b of $('viewTabs').querySelectorAll('[data-view]'))b.classList.toggle('active',b.dataset.view===view);}
}
function project(snapshot){
 const board=buildRfacSectorScope(snapshot,MEMBERS),out=[];
 for(const s of board.sectors)for(const r of s.stocks){
  const row={sector:s.sec,symbol:r.symbol,direction:r.direction,classification:r.classification,ce_pct:r.ce,pe_pct:r.pe,move_pct:r.move,price:r.price,
   oi_bias:r.oiBias,pdh_pdl_broken:r.pdhPdlBroken,pdh_pdl_break_time:r.pdhPdlBreakTime,rusty_level_source:r.levelSource,
   ob_state:'UNAVAILABLE',ob_broken_time:'',ob_retest_breakout_time:'',
   rfac:r.rfac,curr_rfac:r.currRfac,signed_rfac:r.signedRfac,stale:r.stale?1:0,o20:r.o20,peak_cut:r.peakCut};
  out.push(META.fields.map(k=>row[k]??''));
 }return out;
}
async function loadDay(d,t,force=false){
 const key=d+'|'+(t||'latest'),hit=cache.get(key);if(!force&&hit&&(t||Date.now()-hit.at<300000))return hit.value;
 const response=await fetch('/api/panther-signals?date='+encodeURIComponent(d)+'&sources=rusty&view=rusty'+(t?'&cut='+encodeURIComponent(t):''),{cache:'default',signal:controller.signal});
 if(!response.ok)throw new Error(response.status===401?'Session expired. Sign in again.':'Feed unavailable ('+response.status+')');
 const payload=await response.json();if(!Array.isArray(payload.snapshots)||!Array.isArray(payload.cuts))throw new Error('Invalid feed');
 const snapshot=payload.snapshots.filter(s=>s.source==='rusty').at(-1);if(!snapshot)throw new Error('No published snapshot for this session');
 const actual=String(snapshot.cut||snapshot.time).slice(0,5);if(t&&actual!==t)throw new Error('Requested snapshot is unavailable');
 const value={cuts:Object.fromEntries(payload.cuts.map(c=>[c,[]])),actual};value.cuts[actual]=project(snapshot);
 cache.set(key,{at:Date.now(),value});while(cache.size>8)cache.delete(cache.keys().next().value);return value;
}
async function session(d,t='',s=sector,force=false){
 const token=++request;controller?.abort();controller=new AbortController();date=d;sector=s;$('date').value=date;
 try{const loaded=await loadDay(d,t,force);if(token!==request)return;data=loaded.cuts;historical=BASELINE;cut=loaded.actual;
  const cuts=Object.keys(data).sort();$('cut').innerHTML=cuts.map(c=>'<option>'+esc(c)+'</option>').join('');$('slider').max=Math.max(0,cuts.length-1);render();
  $('feedStatus').textContent='Published '+date+' '+cut+' IST · Sector Scope · '+(live?'Latest mode · checks every 5 minutes when eligible':'Historical snapshot · no polling');
 }catch(e){if(e.name==='AbortError'||token!==request)return;$('feedStatus').textContent=e.message+(cut?' · Showing last successful '+date+' '+cut+' snapshot (stale).':'');if(!cut)$('stocks').innerHTML='<tr><td colspan="9" class="empty">'+esc(e.message)+'</td></tr>';}
}
function applyLive1m(liveDoc){
 if(!live||!liveDoc||!Array.isArray(liveDoc.rows)||!liveDoc.rows.length||!cut)return;
 const lc=String(liveDoc.cut||liveDoc.time||'').slice(0,5);
 if(!lc||lc<=cut)return;
 const bySym=new Map();
 for(const raw of liveDoc.rows){if(Array.isArray(raw)&&raw.length>=12)bySym.set(String(raw[0]||'').toUpperCase(),raw);}
 if(!bySym.size)return;
 const base=data[cut]||[];
 if(!base.length)return;
 const fi=Object.fromEntries(META.fields.map((k,i)=>[k,i]));
 data[cut]=base.map(arr=>{
  const sym=String(arr[fi.symbol]||'').toUpperCase();
  const lr=bySym.get(sym);if(!lr)return arr;
  const copy=[...arr];
  const sgn=lr[5]==='B'?'BULL':'BEAR',rf=Number(lr[3]),rfc=Number(lr[4]);
  copy[fi.price]=Number(lr[1]);copy[fi.move_pct]=Number(lr[2]);copy[fi.direction]=sgn;
  copy[fi.rfac]=Math.max(rf,Number(copy[fi.rfac]||0));copy[fi.curr_rfac]=rfc;
  copy[fi.signed_rfac]=sgn==='BULL'?copy[fi.rfac]:-copy[fi.rfac];
  copy[fi.stale]=(copy[fi.rfac]>=1.2&&(copy[fi.rfac]-rfc)>=0.5)?1:0;
  copy[fi.peak_cut]=String(lr[6]||lc);copy[fi.o20]=Number(lr[7]);
  if(Number(lr[8])===1){copy[fi.pdh_pdl_broken]='YES';if(!copy[fi.pdh_pdl_break_time])copy[fi.pdh_pdl_break_time]=String(lr[9]||lc);}
  return copy;
 });
 liveCut=lc;render();
 $('feedStatus').textContent='Live 1m '+date+' '+lc+' IST (5m base '+cut+') · Sector Scope · updates every 1 min while visible';
}
async function pullLive1m(){
 if(!live||document.hidden||sessionPollingDelay(date,60000)!==60000)return;
 liveCtrl?.abort();liveCtrl=new AbortController();lastLiveFetch=Date.now();
 try{
  const r=await fetch('/api/rfac-live?date='+encodeURIComponent(date),{cache:'default',signal:liveCtrl.signal});
  if(!r.ok)return;const j=await r.json();if(j&&j.date===date&&j.live)applyLive1m(j.live);
 }catch{}
}
function selectCut(t){live=false;liveCut='';clearTimeout(liveTimer);liveCtrl?.abort();session(date,t);schedule();}
function schedule(){
 clearTimeout(timer);clearTimeout(liveTimer);
 const delay=live&&!document.hidden?sessionPollingDelay(date,300000):null;
 if(delay!==null)timer=setTimeout(()=>{if(!document.hidden&&live){lastFetch=Date.now();liveCut='';session(date,'',sector,true);}schedule();},delay);
 if(live&&!document.hidden&&sessionPollingDelay(date,60000)===60000)liveTimer=setTimeout(()=>{void pullLive1m().finally(()=>{if(live&&!document.hidden)schedule();});},60000);
}
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden&&live&&sessionPollingDelay(date,300000)!==null&&Date.now()-lastFetch>=300000){lastFetch=Date.now();liveCut='';session(date,'',sector,true);}
 else if(!document.hidden&&live&&sessionPollingDelay(date,60000)===60000&&Date.now()-lastLiveFetch>=45000){void pullLive1m();}
 schedule();
});
window.addEventListener('pagehide',()=>{controller?.abort();liveCtrl?.abort();clearTimeout(timer);clearTimeout(liveTimer);});
function renderMarket(){
 const unique=[...new Map(rows.map(r=>[r.symbol,r])).values()];
 for(const side of ['BULL','BEAR']){
  const a=unique.filter(r=>r.direction===side&&num(r.rfac)!==null);
  const value=avgKey(a,'rfac');
  const boosted=a.filter(r=>num(r.rfac)>=1.5).length;
  $('market'+(side==='BULL'?'Bull':'Bear')).innerHTML='<small class="'+(side==='BULL'?'bull':'bear')+'">'+side+' AVG R.FAC · '+a.length+' STOCKS</small><strong>'+fmt(value)+'</strong><span class="multiple">'+boosted+' ≥1.5</span><span class="baseline">Intraday momentum</span>';
 }
}
function computeSectorCards(){
 return activeSectorNames().map(sec=>{
  const secRows=rows.filter(r=>r.sector===sec);
  const a=secRows.filter(r=>num(r.rfac)!==null&&r.direction!=='UNAVAILABLE');
  const bull=a.filter(r=>r.direction==='BULL').length,bear=a.filter(r=>r.direction==='BEAR').length;
  const score=top5Score(secRows),net=avgKey(a,'signed_rfac'),avg=avgKey(a,'rfac'),boosted=a.filter(r=>num(r.rfac)>=1.5).length;
  return {sec,rows:secRows,valid:a,bull,bear,n:a.length,total:new Set(MEMBERS[sec]||[]).size,score,net,avg,boosted};
 }).sort((a,b)=>(b.score??-Infinity)-(a.score??-Infinity)||a.sec.localeCompare(b.sec));
}
function renderTowers(cardsArg){
 const cards=cardsArg||computeSectorCards();
 const topPos=cards.filter(c=>c.score!==null&&c.score>0).slice(0,3);
 const topNeg=cards.filter(c=>c.score!==null&&c.score<0).sort((a,b)=>(a.score??0)-(b.score??0)).slice(0,3);
 if($('top3Strip')){
  $('top3Strip').innerHTML='<div class="top3group"><span class="top3label bull">▲ TOP 3 BULL</span>'+(topPos.map(c=>'<button class="top3chip bullchip" data-tower="'+esc(c.sec)+'">'+esc(c.sec)+' <span>'+fmt(c.score,true)+'</span></button>').join('')||'<span class="muted" style="font-size:10.5px">None</span>')+'</div><div class="top3group"><span class="top3label bear">▼ TOP 3 BEAR</span>'+(topNeg.map(c=>'<button class="top3chip bearchip" data-tower="'+esc(c.sec)+'">'+esc(c.sec)+' <span>'+fmt(c.score,true)+'</span></button>').join('')||'<span class="muted" style="font-size:10.5px">None</span>')+'</div>';
 }
 const maxAbs=Math.max(1.5,...cards.map(c=>Math.abs(c.score??0)));
 const axisMax=maxAbs>=2?Math.ceil(maxAbs):Math.ceil(maxAbs*2)/2;
 const W=1180,H=295,left=46,right=16,zero=122,halfH=96,scale=halfH/axisMax,gap=(W-left-right)/Math.max(cards.length,1);
 const ticks=[-axisMax,-axisMax/2,0,axisMax/2,axisMax];
 let svg='<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="Daily sector score towers">';
 for(const v of ticks){const y=zero-v*scale;svg+='<line x1="'+left+'" x2="'+(W-right)+'" y1="'+y.toFixed(1)+'" y2="'+y.toFixed(1)+'" stroke="'+(v===0?'#52657a':'#243140')+'" stroke-dasharray="'+(v===0?'':'3 5')+'"/><text x="'+(left-8)+'" y="'+(y+4).toFixed(1)+'" text-anchor="end" fill="#8293a9" font-size="10">'+(v>0?'+':'')+v.toFixed(1)+'</text>';}
 for(const [i,d] of cards.entries()){
  const x=left+gap*(i+.5),v=d.score??0,y=zero-Math.max(v,0)*scale,ht=Math.max(2,Math.abs(v)*scale),color=d.score===null?'#546274':v>=0?'#4adea8':'#ff7187',active=d.sec===sector;
  svg+='<g class="towerbar" role="button" tabindex="0" data-tower="'+esc(d.sec)+'" aria-label="'+esc(d.sec)+': '+(d.score===null?'unavailable':fmt(v,true)+' Sector Score')+'"><title>'+esc(d.sec)+' · Sector Score '+fmt(d.score,true)+' · Net R.Fac '+fmt(d.net,true)+' · Avg R.Fac '+fmt(d.avg)+' · Bull '+d.bull+' / Bear '+d.bear+' · Boosted ≥1.5: '+d.boosted+'</title><rect x="'+(x-15).toFixed(1)+'" y="'+y.toFixed(1)+'" width="30" height="'+ht.toFixed(1)+'" rx="3" fill="'+color+'" opacity="'+(active?1:.78)+'" stroke="'+(active?'#e5edf7':'none')+'"/><text x="'+x.toFixed(1)+'" y="'+(v>=0?y-6:y+ht+13).toFixed(1)+'" text-anchor="middle" font-size="10.5" font-weight="650" fill="'+color+'">'+(d.score===null?'—':fmt(v,true))+'</text><text transform="translate('+(x-3).toFixed(1)+',235) rotate(32)" font-size="10" fill="'+(active?'#fff':'#9aacc1')+'">'+esc(d.sec)+'</text></g>';
 }
 $('towerChart').innerHTML=svg+'</svg>';$('towerStamp').textContent=date+' · '+(liveCut||cut)+' IST'+(liveCut?' · LIVE 1m':'');
}
function renderTfGrid(cards){
 if(!$('tfGrid'))return;
 const q=($('tfSearch')?.value||'').trim().toUpperCase();
 const sideF=$('tfSide')?.value||'ALL';
 const sortK=$('tfCardSort')?.value||'rfac';
 const hideS=Boolean($('tfHideStale')?.checked);
 let shownCards=0,shownStocks=0;
 $('tfGrid').innerHTML=cards.map(c=>{
  const list=c.rows.filter(r=>(!q||r.symbol.includes(q)||c.sec.includes(q))&&(sideF==='ALL'||r.direction===sideF)&&(!hideS||Number(r.stale)!==1)).sort((a,b)=>{
   if(sortK==='move_pct')return (Math.abs(num(b.move_pct)??-1)-Math.abs(num(a.move_pct)??-1))||a.symbol.localeCompare(b.symbol);
   const av=num(a[sortK]),bv=num(b[sortK]);
   return av===null?bv===null?a.symbol.localeCompare(b.symbol):1:bv===null?-1:(bv-av)||a.symbol.localeCompare(b.symbol);
  });
  if(q&&!list.length)return '';
  shownCards++;shownStocks+=list.length;
  const upPct=c.n?c.bull/c.n*100:0,dnPct=c.n?c.bear/c.n*100:0;
  const scCls=(c.score??0)>=0?'bull':'bear';
  const rowsHtml=list.map(r=>{
   const rf=num(r.rfac),rfCls=rf!==null&&rf>=2?'hot':rf!==null&&rf>=1.5?'boost':'';
   const mv=num(r.move_pct),mvCls=mv>0?'bull':mv<0?'bear':'muted';
   const sgn=r.direction==='BULL'?'<span class="sgn-pill bull" title="Bullish">▲</span>':r.direction==='BEAR'?'<span class="sgn-pill bear" title="Bearish">▼</span>':'<span class="sgn-pill neu">•</span>';
   return '<tr><td><a class="symbol" href="/chart-link?symbol='+encodeURIComponent(r.symbol)+'" target="_blank" rel="noopener" title="Open '+esc(r.symbol)+' in TradingCharts (5m)" style="color:#e5edf7">'+esc(r.symbol)+'</a>'+(Number(r.stale)===1?'<span class="stale">STALE</span>':'')+'</td><td class="'+mvCls+'">'+fmt(r.move_pct,true)+'%</td><td><span class="rf-pill '+rfCls+'">'+fmt(r.rfac)+'</span></td><td>'+sgn+'</td><td><button class="icon" data-add="'+esc(r.symbol)+'" title="Add '+esc(r.symbol)+' to Charts Watchlist">'+(watchlist.has(r.symbol)?'✓':'+')+'</button></td></tr>';
  }).join('')||'<tr><td colspan="5" class="empty" style="padding:14px">No matching stocks</td></tr>';
  return '<article class="tf-card '+(c.sec===sector?'highlight':'')+'" id="tf-card-'+esc(c.sec.replace(/[^A-Z0-9]/g,'_'))+'" data-card-sec="'+esc(c.sec)+'"><div class="tf-card-head"><div class="tf-card-top"><span class="tf-card-title">'+esc(c.sec)+'</span><span class="tf-score-pill '+scCls+'">'+fmt(c.score,true)+'</span><button class="icon" data-deep="'+esc(c.sec)+'" title="Open full Deep Dive">Deep ↗</button></div><div class="tf-card-meta"><span class="bull">↑ '+c.bull+'</span><span class="bear">↓ '+c.bear+'</span><span>⚡'+c.boosted+'</span><div class="breadth"><i style="width:'+upPct.toFixed(1)+'%;background:var(--green)"></i><i style="width:'+dnPct.toFixed(1)+'%;background:var(--red)"></i></div><span>'+c.n+'/'+c.total+'</span></div></div><div class="tf-card-body"><table><thead><tr><th>SYMBOL</th><th>%</th><th>R.FAC</th><th>SGN</th><th></th></tr></thead><tbody>'+rowsHtml+'</tbody></table></div></article>';
 }).join('')||'<div class="empty">No matching sectors or stocks.</div>';
 if($('tfScopeMeta'))$('tfScopeMeta').textContent=shownCards+' sectors · '+shownStocks+' constituent rows';
}
function renderHeatmap(cards){
 if(!$('tfHeatmap'))return;
 const sorted=[...cards].sort((a,b)=>Math.abs(b.score??0)-Math.abs(a.score??0));
 $('tfHeatmap').innerHTML=sorted.map(c=>{
  const scCls=(c.score??0)>=0?'bull':'bear';
  const tiles=[...c.rows].sort((a,b)=>(num(b.rfac)??-1)-(num(a.rfac)??-1)).map(r=>'<a class="hm-tile" href="/chart-link?symbol='+encodeURIComponent(r.symbol)+'" target="_blank" rel="noopener" title="Open '+esc(r.symbol)+' in TradingCharts (5m)" style="background:'+heatColor(r.move_pct)+'"><button type="button" class="hm-wl" data-add="'+esc(r.symbol)+'" title="Add '+esc(r.symbol)+' to Charts Watchlist">'+(watchlist.has(r.symbol)?'✓':'+')+'</button><b style="padding-right:18px">'+esc(r.symbol)+'</b><span>'+fmt(r.move_pct,true)+'%</span><small>R.Fac '+fmt(r.rfac)+'</small></a>').join('');
  return '<div class="hm-sector"><div class="hm-head"><b style="font-size:12.5px">'+esc(c.sec)+'</b><span class="tf-score-pill '+scCls+'">'+fmt(c.score,true)+'</span></div><div class="hm-tiles">'+(tiles||'<span class="muted">No active stocks</span>')+'</div></div>';
 }).join('');
}
function focusSector(secName){
 sector=secName;bucket='ALL';render();
 if(view==='scope'){const el=$('tf-card-'+secName.replace(/[^A-Z0-9]/g,'_'));el?.scrollIntoView?.({behavior:'smooth',block:'center'});}
 else if(view==='deep'){$('detailWorkspace')?.scrollIntoView?.({behavior:'smooth',block:'start'});}
}
function chooseTower(e){const b=e.target.closest('[data-tower]');if(!b)return;focusSector(b.dataset.tower);}
$('towerChart').onclick=chooseTower;$('towerChart').onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();chooseTower(e);}};
if($('top3Strip'))$('top3Strip').onclick=chooseTower;
function matchBucket(r,b){
 const rf=num(r.rfac);if(b==='ALL')return true;
 if(b==='BULL_BOOST')return r.direction==='BULL'&&rf!==null&&rf>=1.5;
 if(b==='BEAR_BOOST')return r.direction==='BEAR'&&rf!==null&&rf>=1.5;
 if(b==='BULL_EARLY')return r.direction==='BULL'&&rf!==null&&rf<1.5;
 if(b==='BEAR_EARLY')return r.direction==='BEAR'&&rf!==null&&rf<1.5;
 if(b==='STALE')return Number(r.stale)===1;
 return true;
}
function render(){
 rows=(data[cut]||[]).map(values=>Object.fromEntries(META.fields.map((k,i)=>[k,values[i]])));
 $('clock').textContent=(liveCut||cut)+' IST';$('slider').value=Object.keys(data).sort().indexOf(cut);$('cut').value=cut;
 renderMarket();
 const cards=computeSectorCards();
 renderTowers(cards);
 renderTfGrid(cards);
 renderHeatmap(cards);
 const groups=Object.entries(MEMBERS).map(([name,members])=>{
  const a=rows.filter(r=>r.sector===name),valid=a.filter(r=>num(r.rfac)!==null&&r.direction!=='UNAVAILABLE');
  const bull=valid.filter(r=>r.direction==='BULL').length,bear=valid.filter(r=>r.direction==='BEAR').length;
  const boost=valid.filter(r=>num(r.rfac)>=1.5).length;
  return {name,a,valid,score:top5Score(a),net:avgKey(valid,'signed_rfac'),avg:avgKey(valid,'rfac'),bull,bear,boost,total:new Set(members).size};
 });
 const mode=$('sectorSort').value;
 groups.sort((a,b)=>mode==='name'?a.name.localeCompare(b.name):mode==='abs'?(Math.abs(b.score??-1)-Math.abs(a.score??-1)):mode==='net'?((b.net??-Infinity)-(a.net??-Infinity)):mode==='avg'?((b.avg??-Infinity)-(a.avg??-Infinity)):mode==='boost'?(b.boost-a.boost):mode==='bull'?(b.bull-a.bull):mode==='bear'?(b.bear-a.bear):((b.score??-Infinity)-(a.score??-Infinity))||a.name.localeCompare(b.name));
 if(!groups.find(s=>s.name===sector))sector=groups[0].name;
 $('sectors').innerHTML=groups.map((s,i)=>'<button class="sector '+(s.name===sector?'selected':'')+'" data-sector="'+esc(s.name)+'"><div class="sector-top"><span class="rank">'+String(i+1).padStart(2,'0')+'</span><span class="sector-name">'+esc(s.name)+'</span><span class="bias '+((s.score??0)>=0?'bull':'bear')+'">'+fmt(s.score,true)+'</span></div><div class="sector-sub"><span class="bull">↑ '+s.bull+'</span><span class="bear">↓ '+s.bear+'</span><span>⚡'+s.boost+'</span><span>'+s.valid.length+'/'+s.total+'</span></div><div class="breadth"><i style="width:'+(s.valid.length?s.bull/s.valid.length*100:0)+'%;background:var(--green)"></i><i style="width:'+(s.valid.length?s.bear/s.valid.length*100:0)+'%;background:var(--red)"></i></div></button>').join('');
 const s=groups.find(g=>g.name===sector);
 const sb=avgKey(s.valid.filter(r=>r.direction==='BULL'),'rfac'),sr=avgKey(s.valid.filter(r=>r.direction==='BEAR'),'rfac');
 $('intro').innerHTML='<div><div class="eyebrow">03 / SECTOR BREAKDOWN</div><div class="sector-title">'+esc(sector)+'</div><span class="muted">'+date+' · '+cut+' IST · '+s.valid.length+'/'+s.total+' active</span></div><div class="stat"><small>DAILY SECTOR SCORE</small><b class="'+((s.score??0)>=0?'bull':'bear')+'">'+fmt(s.score,true)+'</b><span class="baseline">Sector momentum score</span></div><div class="stat"><small>AVG R.FAC · '+s.boost+' BOOSTED</small><b>'+fmt(s.avg)+'</b><span class="baseline">Net R.Fac '+fmt(s.net,true)+'</span></div><div class="stat"><small class="bull">BULL AVG R.FAC · '+s.bull+'</small><b>'+fmt(sb)+'</b></div><div class="stat"><small class="bear">BEAR AVG R.FAC · '+s.bear+'</small><b>'+fmt(sr)+'</b></div>';
 const buckets=[
  {id:'ALL',label:'All stocks',cls:''},
  {id:'BULL_BOOST',label:'Bull Boost ≥1.5',cls:'bull'},
  {id:'BEAR_BOOST',label:'Bear Boost ≥1.5',cls:'bear'},
  {id:'BULL_EARLY',label:'Bull Early <1.5',cls:'bull'},
  {id:'BEAR_EARLY',label:'Bear Early <1.5',cls:'bear'},
  {id:'STALE',label:'Stale Reversals',cls:''},
 ];
 $('flows').innerHTML=buckets.map(b=>{
  const sub=s.a.filter(r=>matchBucket(r,b.id));
  return '<button class="flow '+(bucket===b.id?'active':'')+'" data-bucket="'+b.id+'"><span class="flow-name '+b.cls+'">'+esc(b.label)+'</span><span class="flow-value">'+fmt(avgKey(sub,'rfac'))+'</span><span class="flow-count">'+sub.length+' stocks</span></button>';
 }).join('');
 const q=$('search').value.trim().toUpperCase();
 visible=s.a.filter(r=>matchBucket(r,bucket)&&(!q||r.symbol.includes(q))&&($('side').value==='ALL'||r.direction===$('side').value)&&(!$('hideStale').checked||Number(r.stale)!==1)).sort((a,b)=>{
  const x=num(a[sort]),y=num(b[sort]);
  return x===null?y===null?a.symbol.localeCompare(b.symbol):1:y===null?-1:(desc?y-x:x-y)||a.symbol.localeCompare(b.symbol);
 });
 $('stocks').innerHTML=visible.map(r=>{
  const rf=num(r.rfac),rfCls=rf!==null&&rf>=2?'hot':rf!==null&&rf>=1.5?'boost':'';
  return '<tr><td><a class="symbol" href="/chart-link?symbol='+encodeURIComponent(r.symbol)+'" target="_blank" rel="noopener" style="color:#e5edf7" title="Open '+esc(r.symbol)+' in TradingCharts (5m)">'+esc(r.symbol)+'</a><span class="sub '+(r.direction==='BULL'?'bull':r.direction==='BEAR'?'bear':'')+'"> '+esc(r.direction)+'</span><div class="sub">'+esc(r.classification)+'</div></td><td><span class="rf-pill '+rfCls+'">'+fmt(r.rfac)+'</span><div class="sub">'+(r.peak_cut?'Peak '+esc(r.peak_cut):'—')+'</div></td><td>'+fmt(r.curr_rfac)+(Number(r.stale)===1?'<span class="stale">STALE</span>':'')+'<div class="sub">9:20 '+fmt(r.o20)+'</div></td><td class="'+(num(r.move_pct)>0?'bull':num(r.move_pct)<0?'bear':'muted')+'">'+fmt(r.move_pct,true)+'%</td><td><b>'+fmt(r.oi_bias)+'</b></td><td><span class="'+(num(r.ce_pct)<0?'bull':'muted')+'">'+fmt(r.ce_pct,true)+'</span> / <span>'+fmt(r.pe_pct,true)+'</span></td><td>'+pill(r.pdh_pdl_broken,r.rusty_level_source==='OR'?'OR now':hm(r.pdh_pdl_break_time))+'</td><td><button class="icon" data-add="'+esc(r.symbol)+'" aria-label="Add '+esc(r.symbol)+' to Charts watchlist">'+(watchlist.has(r.symbol)?'✓':'+')+'</button></td><td><div class="actions"><a class="icon" href="/chart-link?symbol='+encodeURIComponent(r.symbol)+'" target="_blank" rel="noopener" aria-label="Open '+esc(r.symbol)+' in TradingCharts">TC ↗</a><a class="icon" href="/charts?symbol='+encodeURIComponent(r.symbol)+'&date='+date+'" target="_top" aria-label="Open '+esc(r.symbol)+' in Charts page">Charts ↗</a></div></td></tr>';
 }).join('')||'<tr><td colspan="9" class="empty">'+(cut&&cut<'09:25'?'Waiting for 09:20 IST anchor candle (R.Fac activates at 09:25 IST)…':'No stocks match these filters.')+'</td></tr>';
 $('rowcount').textContent=visible.length+' stocks · '+bucket.replace('_',' ').toLowerCase();
 $('coverage').textContent='Sector Scope · '+date+' '+cut+' IST · '+Object.keys(MEMBERS).length+' sectors';
}
$('date').value=date;$('date').onchange=e=>{const d=e.target.value;if(/^\\d{4}-\\d{2}-\\d{2}$/.test(d))window.top.location.href='/sector?date='+d;};
$('cut').onchange=e=>selectCut(e.target.value);let sliderTimer;$('slider').oninput=e=>{const t=Object.keys(data).sort()[Number(e.target.value)];$('clock').textContent=t+' IST';clearTimeout(sliderTimer);sliderTimer=setTimeout(()=>selectCut(t),180);};
$('prev').onclick=()=>{const a=Object.keys(data).sort();selectCut(a[Math.max(0,a.indexOf(cut)-1)]);};$('next').onclick=()=>{const a=Object.keys(data).sort();selectCut(a[Math.min(a.length-1,a.indexOf(cut)+1)]);};
$('latest').onclick=()=>{live=true;lastFetch=Date.now();session(date,'',sector,true);schedule();};
$('sectorSort').onchange=render;for(const id of ['search','side','hideStale','tfSearch','tfSide','tfCardSort','tfHideStale','includeIndices'])$(id)?.addEventListener(id.endsWith('earch')?'input':'change',render);
if($('viewTabs'))$('viewTabs').onclick=e=>{const b=e.target.closest('[data-view]');if(b)setView(b.dataset.view);};
if($('tfGrid'))$('tfGrid').onclick=e=>{const add=e.target.closest('[data-add]');if(add){parent.postMessage({type:'SECTOR_ADD_WATCHLIST',symbol:add.dataset.add},location.origin);return;}const dp=e.target.closest('[data-deep]');if(dp){sector=dp.dataset.deep;bucket='ALL';setView('deep');render();$('detailWorkspace')?.scrollIntoView?.({behavior:'smooth',block:'start'});}};
if($('tfHeatmap'))$('tfHeatmap').onclick=e=>{const add=e.target.closest('[data-add]');if(add){e.preventDefault();e.stopPropagation();parent.postMessage({type:'SECTOR_ADD_WATCHLIST',symbol:add.dataset.add},location.origin);}};
$('sectors').onclick=e=>{const b=e.target.closest('[data-sector]');if(b){sector=b.dataset.sector;bucket='ALL';render();}};
$('flows').onclick=e=>{const b=e.target.closest('[data-bucket]');if(b){bucket=b.dataset.bucket;render();}};
document.querySelector('thead').onclick=e=>{const b=e.target.closest('[data-sort]');if(b){desc=sort===b.dataset.sort?!desc:true;sort=b.dataset.sort;render();}};
$('stocks').onclick=e=>{const b=e.target.closest('[data-add]');if(b)parent.postMessage({type:'SECTOR_ADD_WATCHLIST',symbol:b.dataset.add},location.origin);};
let hoverLink=null;const clearHover=()=>{if(!hoverLink)return;hoverLink=null;parent.postMessage({type:'SECTOR_HOVER_SYMBOL',symbol:null},location.origin);};document.addEventListener('mouseover',e=>{const a=e.target&&e.target.closest?e.target.closest('a[href*="/chart-link?symbol="]'):null;if(!a||a===hoverLink)return;hoverLink=a;const m=a.getAttribute('href')?.match(/symbol=([^&]+)/);if(m){const r=a.getBoundingClientRect();parent.postMessage({type:'SECTOR_HOVER_SYMBOL',symbol:decodeURIComponent(m[1]),rect:{left:r.left,right:r.right,top:r.top,bottom:r.bottom}},location.origin);}});document.addEventListener('mouseout',e=>{if(!hoverLink)return;if(e.relatedTarget&&hoverLink.contains(e.relatedTarget))return;clearHover();});window.addEventListener('scroll',clearHover,true);
$('help').onclick=()=>$('modal').hidden=false;$('closeHelp').onclick=()=>$('modal').hidden=true;$('modal').onclick=e=>{if(e.target===$('modal'))$('modal').hidden=true;};document.addEventListener('keydown',e=>{if(e.key==='Escape')$('modal').hidden=true;});
$('export').onclick=()=>{const cols=['date','time_ist',...META.fields];const quote=v=>'"'+String(v??'').replace(/"/g,'""')+'"';const text='\\ufeff'+[cols.map(quote).join(','),...visible.map(r=>[date,cut,...META.fields.map(k=>r[k])].map(quote).join(','))].join('\\r\\n');const url=URL.createObjectURL(new Blob([text],{type:'text/csv;charset=utf-8'})),a=document.createElement('a');a.href=url;a.download='sector_scope_rfac_'+date+'_'+cut.replace(':','')+'_'+sector.replaceAll(' ','_')+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
lastFetch=Date.now();session(date,'',sector);schedule();
</script></body></html>`;

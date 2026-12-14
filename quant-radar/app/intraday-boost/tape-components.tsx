import React, {type ReactNode} from 'react';
import {buildTradingChartsUrl} from '@/utils/backend';
import {SECTOR_MEMBERS, TRADEFINDER_INDEX_SECTORS} from '@/utils/sectorMembers';
import industryFallback from '@/app/sector/workspace/industryFallback.json';
import type {RfacStockRow} from '@/utils/rfacSector';
import {LayoutSwitch,NavigationToggle} from './tape-shell';

export type TapeSide = 'bull'|'bear';
export type TapeDirection = 'all'|TapeSide;
export type TapeDrawer = 'surge'|'kairos'|null;
export type TapeSort = 'rfac'|'strength'|'move'|'oiBias'|'rvol'|'pbCut'|'pbCount'|'peakCut';
export type TapeFilters = {
  band:'ALL'|'GE1'|'GE15'|'GE2'|'EARLY';
  clearSky:0|3|5;
  pullback:0|1|2;
  hideStale:boolean;
  pdBroken:boolean;
  noOb:boolean;
  surgeOnly:boolean;
  squeezeOnly:boolean;
  sort:TapeSort;
  descending:boolean;
};
export type TapeRow = {row:RfacStockRow;side:TapeSide;sector?:string;strength:number|null};
const finite = (v:unknown):v is number => typeof v==='number'&&Number.isFinite(v);
const num=(v:unknown)=>finite(v)?v.toFixed(2):'—';
const pct=(v:unknown)=>finite(v)?(v>0?'+':'')+v.toFixed(2)+'%':'—';
const money=(n:unknown)=>finite(n)?'₹'+n.toLocaleString('en-IN',{maximumFractionDigits:2}):'—';
const shortMoney=(n:unknown)=>!finite(n)?'—':Math.abs(n)>=1000?'₹'+(Math.abs(n)/1000).toFixed(1).replace(/\.0$/,'')+'k':money(Math.abs(n));
const signedMoney=(n:unknown)=>finite(n)?(n<0?'−':'+')+shortMoney(n):'—';
const tone=(n:unknown)=>!finite(n)||n===0?'':n>0?'tape-up':'tape-down';
const members = Object.entries(SECTOR_MEMBERS).filter(([name])=>!TRADEFINDER_INDEX_SECTORS.has(name));
const bySymbol = new Map<string,string[]>();
for(const [name,symbols] of members) for(const sym of symbols)
  bySymbol.set(sym,[...(bySymbol.get(sym)||[]),name]);

export const TAPE_SECTOR_MEMBERS:Record<string,string[]> =
  Object.fromEntries(Object.entries(SECTOR_MEMBERS).map(([name,symbols])=>[name,[...symbols]]));
// Extra listings outside the canonical sector baskets and historical fallback.
const additional:Record<string,string[]>={
  'Financial Services': 'ABCAPITAL ANGELONE BAJAJHLDNG CDSL HDFCAMC HUDCO ICICIPRULI IEX IRFC KFINTECH LICI LTF MANAPPURAM MCX MOTILALOFS NUVAMA PAYTM PNBHOUSING POLICYBZR SAMMAANCAP'.split(' '),
  Healthcare:['MAXHEALTH','PPLPHARMA','SYNGENE'],
  'Construction Materials':['DALBHARAT'],
  'Automobile and Auto Components':['EXIDEIND'],
  'Consumer Services':['IRCTC'],
  'Information Technology':['TATATECH'],
  Power:['TORNTPOWER'],
};
for(const [name,symbols] of [...Object.entries(industryFallback),...Object.entries(additional)]) for(const sym of symbols) {
  if(bySymbol.has(sym)) continue;
  bySymbol.set(sym,[name]);
  (TAPE_SECTOR_MEMBERS[name] ||= []).push(sym);
}

export function stockSector(symbol:string,selected:string) {
  const names=bySymbol.get(symbol);
  return names?.includes(selected)?selected:names?.[0];
}

export function TapeCommand({cuts,active,selectedCut,currentCut,select,controls,regime,boostedBulls,boostedBears,drawer,
  setDrawer,surgeCount,fundManager,dateStr,isLive,onSectorDetails}:{cuts:string[];active:number;selectedCut:string|null;
  currentCut:string;select:(cut:string|null)=>void;controls?:ReactNode;
  regime:{tier:string;flags:number;label:string;tip:string}|null;boostedBulls:number;boostedBears:number;
  drawer:TapeDrawer;setDrawer:(x:TapeDrawer)=>void;surgeCount:number;
  fundManager:{current_alloc_rs:number;realized_pnl_rs:number}|null;dateStr:string;isLive:boolean;onSectorDetails:()=>void}) {
  const total = boostedBulls+boostedBears;
  const bullPct = total ? Math.round(100*boostedBulls/total) : null;
  const progress=cuts.length>1?Math.max(0,100*active/(cuts.length-1)):0;
  return <header className="tape-command" aria-label="Intraday Boost command bar">
    <div className="tape-identity">
      <NavigationToggle/>
      <div className="tape-wordmark"><span aria-hidden="true">ϟ</span><h1>Intraday Boost</h1></div>
      <span className={isLive?'tape-mode live':'tape-mode'}>{isLive?'Live':'Replay'}</span>
    </div>
    <div className="tape-session">
      <div className="production-controls">{controls}</div>
      <div className="tape-replay">
        <button type="button" aria-label="Previous snapshot" disabled={active<=0} onClick={()=>select(cuts[active-1])}>‹</button>
        <select value={currentCut} aria-label="Snapshot time" onChange={e=>select(e.target.value)} disabled={!cuts.length}>
          {isLive && !cuts.includes(currentCut) && <option value={currentCut}>{currentCut}</option>}{!cuts.length&&<option value="">—</option>}{cuts.map(cut=><option key={cut}>{cut}</option>)}
        </select>
        <button type="button" aria-label="Next snapshot" disabled={!cuts.length||active>=cuts.length-1} onClick={()=>select(cuts[active+1])}>›</button>
        <div className="tape-scrub">
          <input aria-label="Snapshot timeline" type="range" min={0} max={Math.max(0,cuts.length-1)} value={Math.max(0,active)}
            style={{'--scrub':progress+'%'} as React.CSSProperties} disabled={!cuts.length}
            onChange={e=>select(cuts[Number(e.target.value)])}/>
          <div aria-hidden="true"><span>{cuts[0]||'09:15'}</span><span>{cuts.at(-1)||'15:25'}</span></div>
        </div>
        <button type="button" className="tape-latest" disabled={!cuts.length} aria-label="Jump to latest"
          aria-pressed={selectedCut===null} title="Jump to latest" onClick={()=>select(null)}>Latest</button>
      </div>
    </div>
    <div className="tape-pulse">
      {regime ? <span tabIndex={0} className={'tape-regime '+regime.tier} aria-label={'10:00 AM regime · '+regime.label}
        title={regime.tip}><i aria-hidden="true"/> {regime.tier==='trend'?'Trend':regime.tier==='mixed'?'Mixed':'Chop'} {regime.flags}/4</span>
        : <span className="tape-regime">Regime —</span>}
      <div className="tape-pressure" title={total?boostedBulls+' bulls and '+boostedBears+' bears with R.FAC ≥ 1.5 in this snapshot':'No boosted stocks in this snapshot'}>
        <span><b>{bullPct===null?'—':bullPct+'%'}</b> Bull <small>{boostedBulls}</small></span>
        <div className="tape-pressure-track" aria-label={bullPct===null?'No boosted stocks':bullPct+' percent bulls · '+(100-bullPct)+' percent bears'}>
          {bullPct!==null&&<i style={{width:bullPct+'%'}}/>}
        </div>
        <span><b>{bullPct===null?'—':(100-bullPct)+'%'}</b> Bear <small>{boostedBears}</small></span>
      </div>
    </div>
    <div className="tape-panel-buttons">
      <button type="button" className="tape-surge-trigger" aria-controls="tape-surge-panel" aria-expanded={drawer==='surge'}
        onClick={()=>setDrawer(drawer==='surge'?null:'surge')}>⚡ RVOL <span className="tape-button-long">Surges</span> <b>{surgeCount}</b></button>
      <button type="button" className="tape-kairos-trigger" aria-controls="tape-kairos-panel" aria-expanded={drawer==='kairos'}
        onClick={()=>setDrawer(drawer==='kairos'?null:'kairos')}>
        <span className="tape-button-long">Kairos</span> SQZ
        {fundManager&&<span className="tape-bot-money"> {shortMoney(fundManager.current_alloc_rs)} <b className={tone(fundManager.realized_pnl_rs)}>{signedMoney(fundManager.realized_pnl_rs)}</b></span>}
      </button>
      <details className="tape-more">
        <summary aria-label="More page actions" title="More page actions">⋯</summary>
        <div className="tape-more-links">
          <button type="button" onClick={e=>{onSectorDetails(); e.currentTarget.closest('details')?.removeAttribute('open');}}>Sector details</button>
          <a href={'/sector?date='+encodeURIComponent(dateStr)}>Sector Scope ↗</a>
          <a href="/charts">Charts ↗</a>
        </div>
      </details>
    </div>
  </header>;
}

export function TapeRibbon({filters,patch,direction,setDirection,counts,sectors,sector,setSector,search,setSearch,toSplit}:{
  filters:TapeFilters;patch:(change:Partial<TapeFilters>)=>void;direction:TapeDirection;setDirection:(d:TapeDirection)=>void;
  counts:Record<TapeDirection,number>;sectors:string[];sector:string;setSector:(s:string)=>void;search:string;
  setSearch:(s:string)=>void;toSplit:()=>void;}) {
  const chip = (text:string,on:boolean,action:()=>void,cls='') =>
    <button type="button" className={'tape-chip '+cls} aria-pressed={on} onClick={action}>{text}</button>;
  return <section className="tape-ribbon" aria-label="Unified tape filters">
    <div className="tape-ribbon-primary">
      <div className="tape-segment tape-directions" role="group" aria-label="Direction">
        {([['all','All'],['bull','▲ Bulls'],['bear','▼ Bears']] as const).map(([side,label])=><button key={side} type="button"
          aria-pressed={direction===side} onClick={()=>setDirection(side)} className={side}>{label} <span>{counts[side]}</span></button>)}
      </div>
      <div className="tape-presets" role="group" aria-label="Signal presets">
        {chip('🔥 SQZ only',filters.squeezeOnly,()=>patch({squeezeOnly:!filters.squeezeOnly}),'sqz')}
        {chip('⚡ RVOL surge',filters.surgeOnly,()=>patch({surgeOnly:!filters.surgeOnly}),'surge')}
        {chip('Fresh PB ≤15m',filters.pullback===2,()=>patch({pullback:filters.pullback===2?0:2}))}
        <select aria-label="Clear Sky filter" value={filters.clearSky} onChange={e=>patch({clearSky:Number(e.target.value) as 0|3|5})}
          className={filters.clearSky?'tape-filter-active':''}><option value={0}>Clear Sky</option><option value={3}>Clear 3D+</option><option value={5}>Clear 5D</option></select>
        {chip('0-OB',filters.noOb,()=>patch({noOb:!filters.noOb}))}
        {chip('PDH/PDL broken',filters.pdBroken,()=>patch({pdBroken:!filters.pdBroken}))}
        {chip('Hide stale',filters.hideStale,()=>patch({hideStale:!filters.hideStale}))}
      </div>
    </div>
    <div className="tape-ribbon-secondary">
      <select aria-label="R.FAC band" value={filters.band} onChange={e=>patch({band:e.target.value as TapeFilters['band']})}>
        <option value="ALL">R.FAC · All</option><option value="GE1">R.FAC ≥ 1.0</option><option value="GE15">R.FAC ≥ 1.5</option>
        <option value="GE2">R.FAC ≥ 2.0</option><option value="EARLY">R.FAC · Early</option>
      </select>
      <select aria-label="Sector filter" value={sector} onChange={e=>setSector(e.target.value)}>
        <option value="">All sectors</option>{sectors.map(s=><option key={s}>{s}</option>)}
      </select>
      <input value={search} onChange={e=>setSearch(e.target.value)} aria-label="Search stocks" placeholder="Search stock…"/>
      <select aria-label="Sort by" value={filters.sort} onChange={e=>patch({sort:e.target.value as TapeSort})}>
        <option value="rfac">Sort · R.FAC</option><option value="strength">Sector strength</option><option value="move">% Move</option>
        <option value="oiBias">OI Bias</option><option value="rvol">RVOL</option><option value="pbCut">Fresh PB</option>
        <option value="pbCount">Pullback count</option><option value="peakCut">Peak time</option>
      </select>
      <button type="button" aria-label={filters.descending?'Sort ascending':'Sort descending'}
        title={filters.descending?'Sort ascending':'Sort descending'} onClick={()=>patch({descending:!filters.descending})}>{filters.descending?'↓':'↑'}</button>
      <select aria-label="Pullback filter" value={filters.pullback} onChange={e=>patch({pullback:Number(e.target.value) as 0|1|2})}>
        <option value={0}>All pullbacks</option><option value={1}>Has pullback</option><option value={2}>Fresh ≤15m</option>
      </select>
      <LayoutSwitch layout="unified" select={mode=>{if(mode==='split')toSplit();}}/>
    </div>
  </section>;
}

const arrow=(n:number|null)=>!finite(n)?'—':n>0?'↑':n<0?'↓':'→';

export function TapeTable({rows,sort,descending,setSort,squeezes,surges,watchlist,onWatch,isFresh}:{rows:TapeRow[];
  sort:TapeSort;descending:boolean;setSort:(s:TapeSort)=>void;
  squeezes:Map<string,{status:string;arm_hm:string;trig_hm?:string}>;
  surges:Map<string,{a_plus?:boolean;bar_hm:string;rvol:number}>;watchlist:string[];onWatch:(s:string)=>void;
  isFresh:(r:RfacStockRow)=>boolean;}) {
  const sortable=(name:TapeSort,label:string)=><button type="button" className={sort===name?'active':''}
    onClick={()=>setSort(name)}>{label}{sort===name&&<span aria-hidden="true">{descending?' ↓':' ↑'}</span>}</button>;
  return <section className="tape-board" aria-label="Unified momentum tape">
    <div className="tape-table-scroll">
    <table>
      <colgroup><col className="tape-col-stock"/><col className="tape-col-signal"/><col className="tape-col-rfac"/><col className="tape-col-strength"/><col className="tape-col-move"/>
        <col className="tape-col-oi"/><col className="tape-col-volume"/><col className="tape-col-structure"/><col className="tape-col-actions"/></colgroup>
      <thead><tr><th scope="col">Stock / direction</th><th scope="col">Signals</th><th scope="col">{sortable('rfac','R.FAC')}</th><th scope="col">{sortable('strength','Sector strength')}</th>
        <th scope="col">{sortable('move','Move')} / LTP</th><th scope="col">{sortable('oiBias','OI flow / bias')}</th>
        <th scope="col">{sortable('rvol','RVOL')}</th><th scope="col">Structure</th><th scope="col">Actions</th></tr></thead>
      <tbody>
      {rows.map(({row:r,side,sector,strength},i)=>{
        const bull=side==='bull';
        const sectors=bySymbol.get(r.symbol)||[];
        const squeeze=squeezes.get(r.symbol);
        const surge=surges.get(r.symbol);
        const hasSurge=Boolean(surge||r.surgeTime);
        const plus=Boolean(surge?.a_plus||r.surgeAPlus);
        const ob=bull?r.overheadR:r.underlyingS;
        const obPrice=bull?r.nextRPrice:r.nextSPrice;
        const clear=bull?r.clearBull:r.clearBear;
        const level=r.levelSource==='OR'?'OR':bull?'PDH':'PDL';
        const held=r.pdhPdlBroken;
        const priorities=[
          squeeze&&{type:'sqz',name:squeeze.status==='CONFIRMED'?'🔥 SQZ':'◇ SQZ',tip:'Squeeze '+squeeze.status.toLowerCase()+' · '+(squeeze.trig_hm||squeeze.arm_hm)},
          hasSurge&&{type:'surge',name:plus?'⚡ A+':'⚡ P97',tip:'RVOL surge · '+(surge?.bar_hm||r.surgeTime)+(finite(surge?.rvol)?' · '+num(surge.rvol)+'×':'')},
          ob===0&&{type:'ob',name:'0-OB',tip:bull?'Zero overhead order blocks':'Zero underlying order blocks'},
          isFresh(r)&&{type:'pullback',name:'Fresh PB',tip:'Pullback '+r.pbCount+' · '+r.pbCut},
          clear>0&&{type:'clear',name:'CS'+clear,tip:'Clear Sky '+clear+'D'},
        ].filter(Boolean) as {type:string;name:string;tip:string}[];
        const added=watchlist.includes(r.symbol);
        return <tr key={r.symbol} className={side+(squeeze||plus?' priority':'')}>
          <td className="tape-stock-cell">
            <div className="tape-stock"><span className="tape-rank">{i+1}</span><strong data-mini-chart={r.symbol}>{r.symbol}</strong>
              <span className="tape-direction">{bull?'▲ BULL':'▼ BEAR'}</span></div>
            <small className="tape-sector" title={sectors.join(' · ')}>{sector||'—'}</small>
          </td>
          <td><div className="tape-stack" title={priorities.map(s=>s.tip).join(' · ')}>
            {priorities.length?priorities.slice(0,3).map(s=><span key={s.type} className={'tape-badge '+s.type} title={s.tip}>{s.name}</span>):<span className="tape-muted">—</span>}
          </div></td>
          <td className="tape-rfac"><div><strong>{num(r.rfac)}</strong></div>
            {r.stale&&<small className="tape-stale">STALE</small>}
          </td>
          <td className={'tape-strength '+tone(strength)} title={sector?sector+' · Daily sector score':'Sector unavailable'}>
            {finite(strength)&&strength>0?'+':''}{num(strength)}
          </td>
          <td className="tape-move"><strong className={tone(r.move)}>{pct(r.move)}</strong><small>{money(r.price)}</small></td>
          <td className="tape-flow" title={r.classification+' · PE '+pct(r.pe)+' · CE '+pct(r.ce)}>
            <span>PE {arrow(r.pe)} / CE {arrow(r.ce)}</span><small className={tone(r.oiBias)}>Bias {num(r.oiBias)}</small>
          </td>
          <td className="tape-volume" title={r.rvolSamples>0?r.rvolSamples+' prior sessions':undefined}>
            {finite(r.rvol)?<strong className={r.rvol>=3?'high':''}>{num(r.rvol)}×</strong>:'—'}
          </td>
          <td><div className="tape-structure">
            <span className={held==='YES'?'broken':''} title={held==='UNAVAILABLE'?'Level status unavailable':undefined}>
              {level} {held==='YES'?'✓':held==='NO'?'hold':'—'}{r.pdhPdlBreakTime?' '+r.pdhPdlBreakTime:''}</span>
            {r.pbCount>0&&<span className={isFresh(r)?'fresh':''} title={r.pbHist.join(' · ')}>PB{r.pbCount} {r.pbCut}</span>}
            {clear>0&&<span className="clear">CS{clear}</span>}
            {ob!==null&&ob>0&&finite(obPrice)&&finite(r.price)&&r.price>0&&<span title={ob+' structure levels · next '+money(obPrice)}>{pct((obPrice/r.price-1)*100)} {bull?'R':'S'}</span>}
          </div></td>
          <td><div className="tape-actions">
            <button type="button" className="watch-add" disabled={added} aria-label={'Add '+r.symbol+' to Charts watchlist'}
              title={added?'Already in watchlist':'Add to watchlist'} onClick={()=>onWatch(r.symbol)}>{added?'✓':'+'}<span> Watchlist</span></button>
            <a className="tv-link" href={buildTradingChartsUrl(r.symbol,r.symbol)} target="_blank" rel="noopener noreferrer"
              aria-label={'Open '+r.symbol+' on TradingCharts'}><span>Chart </span>↗</a>
          </div></td>
        </tr>;
      })}
      {!rows.length&&<tr><td colSpan={9} className="tape-empty">No stocks match the current filters.</td></tr>}
      </tbody>
    </table>
    </div>
  </section>;
}


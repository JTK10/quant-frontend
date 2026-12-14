import {useChartsNavigation} from '@/components/ChartsNavigation';
type Layout = 'unified'|'split';
export function NavigationToggle() {
  const nav=useChartsNavigation();
  return <button type="button" className="tape-nav-control" aria-controls="main-navigation"
    aria-expanded={!nav.hidden} aria-label={nav.hidden?'Show navigation':'Hide navigation'}
    title={nav.hidden?'Show navigation':'Hide navigation'} onClick={nav.toggle}>
    <span aria-hidden="true">☰</span><span className="tape-nav-label">{nav.hidden?'Show nav':'Hide nav'}</span>
  </button>;
}
export function LayoutSwitch({layout,select}:{layout:Layout;select:(mode:Layout)=>void}) {
  return <div className="tape-segment tape-layout" role="group" aria-label="Table layout">
    <button type="button" aria-pressed={layout==='unified'} onClick={()=>select('unified')}>≡ Unified</button>
    <button type="button" aria-pressed={layout==='split'} onClick={()=>select('split')}>◫ Split</button>
  </div>;
}

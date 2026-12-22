import {CandidateInspector} from './views/evolve/CandidateInspector';
import {useEffect,useState,useRef} from 'react';
import {ScoreChart} from './views/evolve/ScoreChart';
import {EvolveTree} from './views/evolve/EvolveTree';
import {EvolveNodeList} from './views/evolve/EvolveNodeList';
import './styles/evolve.css';
import './replay.css';
import {scoreScale} from './scoreScale';

const pct=(n:number)=>(n*100).toFixed(1).replace(/\.0$/,'')+'%';
const num=(n:number|undefined|null)=>n==null?'未知':n.toLocaleString('en-US');
const dur=(n:number|null|undefined)=>n==null?'未知':n<60?n.toFixed(0)+' 秒':Math.floor(n/60)+' 分 '+String(Math.round(n%60)).padStart(2,'0')+' 秒';
// The three budget bars (K1/K3/K8): tokens, elapsed time, nodes. A missing
// value is 「未知」— never a zero bar that reads as "free" or "instant". An
// over-limit row is flagged red on the whole line.
function BudgetBar({budget}:{budget:any}){
 if(!budget)return null;
 const rows=[
  {label:'Token',value:budget.modelTokens,limit:budget.maxTokens,over:budget.overTokens,text:num(budget.modelTokens)+' / '+num(budget.maxTokens)},
  {label:'耗时',value:budget.elapsedSeconds,limit:budget.timeoutSeconds,over:budget.elapsedSeconds!=null&&budget.timeoutSeconds!=null&&budget.elapsedSeconds>budget.timeoutSeconds,text:dur(budget.elapsedSeconds)+' / '+dur(budget.timeoutSeconds)},
  {label:'节点',value:budget.nodes,limit:budget.maxNodes,over:budget.overNodes,text:num(budget.nodes)+' / '+num(budget.maxNodes)},
 ];
 return <div className="rp-budget">{rows.map(r=>{
  const ratio=(r.value!=null&&r.limit)?Math.min(1,r.value/r.limit):0;
  return <div className={'rp-budget-row'+(r.over?' is-over':'')} key={r.label}>
   <span className="rp-budget-label">{r.label}</span>
   <div aria-label={r.label} aria-valuemax={100} aria-valuemin={0} aria-valuenow={Math.round(ratio*100)} aria-valuetext={r.text} className="rp-budget-track" role="progressbar"><div className="rp-budget-fill" style={{width:Math.round(ratio*100)+'%'}}/></div>
   <span className="rp-budget-value">{r.text}</span>
  </div>})}</div>;
}
// The header overview (K1): best vs baseline, valid of total, generations,
// algorithm and model tokens — "was this run worth it" before any scrolling.
function Overview({run,program}:{run:any;program:boolean}){
 const o=run.overview;
 if(!o)return null;
 const scoreText=(n:number|null|undefined)=>n==null?'未知':program?String(+n.toPrecision(9)):pct(n);
 const delta=(o.bestScore!=null&&o.baselineScore!=null&&program)?+((o.bestScore-o.baselineScore)).toPrecision(9):null;
 return <div className="rp-overview">
  <div><small>最优得分</small><strong>{scoreText(o.bestScore)}</strong></div>
  <div><small>相对基线</small><strong>{delta==null?'未知':(delta>0?'+':'')+String(delta)}</strong></div>
  <div><small>有效 / 总数</small><strong>{num(o.validNodes)} / {num(o.totalNodes)}</strong></div>
  <div><small>代数</small><strong>{num(o.generations)}</strong></div>
  <div><small>算法</small><strong>{o.algorithm==='puct'?'PUCT':'OpenEvolve'}</strong></div>
  <div><small>Token</small><strong>{num(o.modelTokens)}</strong></div>
 </div>;
}
export function Replay({data}){
 const {title,run}=data, count=run.items.length;
 const goal=run.displayGoal || title;
 const hasSource=Boolean(run.sourceNode && run.hypothesis);
 const program=Boolean(run.metric && run.direction && !run.codec);
 const scoreText=(n:number)=>program?String(n<1 && +n.toPrecision(9)===1 ? n : +n.toPrecision(9)):pct(n);
 const name=(i:number)=>program?(list[i].index===0?"基线":"候选 #"+list[i].index):"候选 "+(i+1);
 const [end,limit]=useState(count),[playing,play]=useState(false);
 const [selected,select]=useState(run.selected??count-1);
 const [compare,setCompare]=useState(false);
 const [expanded,expand]=useState(false);
 const [fit,setFit]=useState(true);
 const [speed,setSpeed]=useState(1100);
 const [inspecting,inspect]=useState(false);
 const drawer=useRef<HTMLDivElement>(null);
 const candidates=[];
 const list=run.items.slice(0,end);
 let best=0;
 for(const [i,x] of list.entries()){
   if(x.score>list[best].score)best=i;
   candidates.push({nodeIndex:i,displayIndex:program?x.index:undefined,parentIndex:x.parent,depth:x.parent==null?0:candidates[x.parent].depth+1,
     score:x.score,gateScore:program ? x.score : (x.gate??x.score),rolloutScore:x.rollout,valid:true,accepted:x.accepted??(i===best)});
 }
 if(run.judge&&end===count)best=run.selected;
 const jump=(n:number)=>{inspect(false);limit(n);select(n-1)};
 const showSource=()=>{
   inspect(true);
   requestAnimationFrame(()=>drawer.current?.scrollIntoView({block:'start'}));
 };
 const pick=(n:number)=>{play(false);select(n);if(program)showSource()};
 useEffect(()=>{
   if(!playing)return;
   if(end>=count){play(false);return}
   const t=setTimeout(()=>jump(end+1),speed);
   return ()=>clearTimeout(t)
 },[playing,end,speed,count]);
 const common={candidates,bestIndex:best,selectedIndex:selected,onSelect:pick};
 const scale=program ? scoreScale(list.map(x=>x.score)) : undefined;
 const view={...common,program,scale:fit ? scale : undefined,baselineScore:list[0].score,bestTestScore:end===count?list[best].validation:undefined};
 const item=list[selected],parent=list[item.parent];
 const finished=program && end===count && list[0].test!=null && list[best].test!=null;
 const metricText=(n:number)=>String(+n.toPrecision(6));
 const metrics=program?[
    ["已评估候选",(end-1)+" / "+(count-1)],["搜索深度",Math.max(...candidates.map(x=>x.depth))],
    [finished?"基线 · 留出":"基线 · 得分",finished?metricText(list[0].test):scoreText(list[0].score)],
    [finished?"优选 · 留出":"当前最优得分",finished?metricText(list[best].test):scoreText(list[best].score)]
 ]:
[["候选",end+" / "+count],["搜索深度",Math.max(...candidates.map(x=>x.depth))],["基线",run.codec?list[0].size+" B":pct(list[0].score)],[run.codec?"优选字节数":run.judge?"优选得分":"最优覆盖率",run.codec?list[best].size+" B":pct(list[best].score)]];
 return <div className="replay">
 <div className="rp-top"><div><small>EVOLVE　/　{run.method==='puct'?'PUCT':'OpenEvolve'}{run.version ? "　·　v"+run.version : ""}{hasSource ? "　·　研究树节点 "+run.sourceNode : ""}</small>
 <h2>{goal.length>150 && !expanded ? goal.slice(0,150)+"…" : goal}</h2>
 {(hasSource || goal.length>150) && <button className="rp-goal" aria-expanded={expanded} onClick={()=>expand(!expanded)}>{expanded?"收起任务":hasSource?"查看假设与完整任务":"完整任务"}</button>}</div>
 <button onClick={()=>pick(best)}>定位最优 ↗</button></div>
 {hasSource&&expanded&&<div className="rp-source"><strong>节点 {run.sourceNode} 的假设</strong><p>{run.hypothesis}</p></div>}
 {program&&<small>项目评估器 · {run.metric} · {run.direction==="minimize"?"越低越好":"越高越好"}　/　留出值仅用于最终验证</small>}
 <Overview run={run} program={program}/>
 <div className="rp-metrics">{metrics.map(([k,v])=><div key={k}><small>{k}</small><strong>{v}</strong></div>)}</div>
 <BudgetBar budget={run.budget}/>
 <div className="rp-controls"><button className="rp-go" onClick={()=>{if(!playing&&end===count)jump(1);play(!playing)}} disabled={count===1}>{playing?"暂停":"回放"}</button>
 <input type="range" aria-label="回放进度" min={1} max={count} value={end} onChange={e=>{play(false);jump(Number(e.target.value))}}/>
 <span>{program?end-1:end} / {program?count-1:count}</span>
 <select aria-label="倍速" value={speed} onChange={e=>setSpeed(Number(e.target.value))}><option value={2200}>0.5×</option><option value={1100}>1×</option><option value={550}>2×</option></select></div>
 <div className="rp-card"><div className="rp-line"><b>得分演进</b><span>{run.codec?"无损 · 原始大小 / (原始大小 + 压缩大小)":program?"归一化得分越高越好":run.judge?"模型盲评 · 归一化得分":"训练词覆盖率 · 0–1"}</span></div>
 {scale && <div className="rp-scale" role="group" aria-label="纵轴范围">
   <button aria-pressed={fit} onClick={()=>setFit(true)}>适应数据</button>
   <button aria-pressed={!fit} onClick={()=>setFit(false)}>完整 0–1</button>
 </div>}
 <ScoreChart view={view as any} onSelect={pick}/></div>
 {program&&list.some(x=>x.repeatOf!=null)&&<small>已评估的候选中有 {list.filter(x=>x.repeatOf!=null).length} 次代码正文重复。选中候选可查看来源。</small>}
 <div className="rp-flow"><div className="rp-card"><div className="rp-line"><b>搜索树</b><span>可拖动、缩放和选择</span></div><EvolveTree {...common}/></div>
 <EvolveNodeList {...common}/></div>
 {program&&inspecting&&<div ref={drawer} className="rp-inspector">
   <CandidateInspector
     key={item.index}
     candidate={{...candidates[selected],nodeIndex:item.index,parentIndex:parent?.index??null,
       changeSummary:item.changeSummary,valid:item.valid??true}}
     childCount={list.filter(x=>x.parent===selected).length}
     sources={item.text?.trim()&&(item.parent==null||parent?.text?.trim())
       ? {before:parent?.text??"",after:item.text} : "missing"}
     best={selected===best} onClose={()=>inspect(false)}
   />
 </div>}
 {program&&end===count&&run.unscored?.length>0&&<section className="rp-card rp-unscored">
   <div className="rp-line"><b>未计分候选 · {run.unscored.length}</b><span>不参与排名</span></div>
   {run.unscored.map(x=><details key={x.index}>
     <summary>候选 #{x.index}　{x.sha.slice(0,12)}</summary>
     {x.text?<pre>{x.text}</pre>:<p>此候选的源码未能通过归档校验。</p>}
   </details>)}
 </section>}
 <div className="rp-card rp-detail">
 {program&&item.repeatOf!=null&&<small>代码正文与{item.repeatOf===0?"基线":"候选 #"+item.repeatOf}相同。比较时忽略文件开头的说明，保留本次计分。</small>}
 <div className="rp-line"><b>{name(selected)}　{scoreText(item.score)}</b><span>{item.parent==null?"基线":"来自"+name(item.parent)}{program&&end===count&&item.test!=null?"　留出 "+run.metric+" "+metricText(item.test):""}{item.validation!==undefined&&end===count?"　留出 "+pct(item.validation):""}</span></div>
 {run.codec?<><p>{item.config.join(" · ")}　{item.size} B</p><pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{item.text}</pre></>:program?<><button onClick={()=>inspecting?inspect(false):pick(selected)} aria-expanded={inspecting}>{inspecting?"收起源码变更":"查看源码变更"}</button><pre>{item.text}</pre></>:<p>{item.text}</p>}
 <div className="rp-tags">{run.terms.map(term=><span key={term} className={item.matched.includes(term)?"hit":""}>{term}</span>)}</div>
 {parent&&<><button aria-expanded={compare} onClick={()=>setCompare(!compare)}>{compare?"收起父候选":"对照父候选"} · {scoreText(parent.score)}</button>{compare&&(program?<pre>{parent.text}</pre>:<p>{parent.text}</p>)}</>}
 <a download={'candidate-'+(program?item.index:selected+1)+(run.codec||program?'.py':'.md')} href={'data:text/plain;charset=utf-8,'+encodeURIComponent(item.text)}>{run.codec||program?"下载候选程序 ↓":"保存正文 ↓"}</a>
 </div>
 </div>
}

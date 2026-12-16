'use client';
import {memo,useMemo,type CSSProperties} from 'react';
import {Archive,Radio,Trash2} from 'lucide-react';
import {isInspectionError,inspectionErrorSymbol} from '@/lib/inspection-error';
import {lensStatusBadge} from '@/lib/inspection-display';
import type {InspectionResult,Sample,Status,StatusSymbol,StatusSymbolLegend} from '@/types';

export type GlobalHistoryEntry={datasetId:string;sample:Sample;result?:InspectionResult;wt:number;position:number};
type Props={samples:Sample[];results:Map<string,InspectionResult>;current:string|null;currentDatasetId?:string;onPick:(id:string)=>void;onArchive?:(wt:number)=>void;onClearHistory?:()=>void;maxRows?:number;history?:GlobalHistoryEntry[];onHistoryPick?:(entry:GlobalHistoryEntry)=>void;capacity?:number;legend?:StatusSymbolLegend|null;customDefectIcons?:Set<string>};
const FALLBACK:Record<Status,StatusSymbol>={OK:{key:'OK',label:'Inspection OK',color:'#35d982',symbol:'✓'},NOK:{key:'NOK',label:'Not OK',color:'#f05262',symbol:'!'},WARN:{key:'WARN',label:'Warning',color:'#f4b740',symbol:'▲'},IDLE:{key:'IDLE',label:'Not inspected',color:'#718397',symbol:'·'}};
export const StatusMatrix=memo(function StatusMatrix({samples,results,current,currentDatasetId,onPick,onArchive,onClearHistory,maxRows=30,history=[],onHistoryPick,capacity=16,legend,customDefectIcons=new Set()}:Props){
 const groups=useMemo(()=>{const byWt=new Map<number,Map<number,GlobalHistoryEntry>>();if(history.length){for(const entry of history){if(!byWt.has(entry.wt))byWt.set(entry.wt,new Map());byWt.get(entry.wt)!.set(entry.position,entry)}}else{for(const sample of samples){if(!byWt.has(sample.wt_index))byWt.set(sample.wt_index,new Map());byWt.get(sample.wt_index)!.set(sample.position,{datasetId:currentDatasetId||'',sample,result:results.get(sample.id),wt:sample.wt_index,position:sample.position})}}return Array.from(byWt.entries()).sort((a,b)=>b[0]-a[0]).slice(0,maxRows)},[history,samples,results,currentDatasetId,maxRows]);
 const symbols=useMemo(()=>Object.fromEntries((legend?.statuses||[]).map(item=>[item.key,item])) as Partial<Record<Status,StatusSymbol>>,[legend]);
 const symbolFor=(status:Status)=>symbols[status]||FALLBACK[status];
 const legendFor=(name:string)=>(legend?.defects||[]).find(item=>(item.match_terms||[]).some(term=>name.toLowerCase().includes(term.toLowerCase())));
 const defectFor=(name:string)=>{const configured=legendFor(name);if(configured&&!customDefectIcons.has(configured.key))return symbolFor(configured.outcome||'NOK');return configured||legend?.fallback_defect||{key:'unknown-defect',label:'Unknown defect',color:symbolFor('NOK').color,symbol:'i'}};
 return <section className="glassPanel matrixPanel productionPanel">
   <div className="productionPanelHead premiumMatrixHead"><div><h2>WT History / Inspection Matrix</h2></div><div className="matrixHeadActions">{onClearHistory&&<button className="clearHistoryButton" onClick={onClearHistory} title="Clear all uploaded datasets and inspection results"><Trash2/><span>Clear history</span></button>}<span className="liveTag"><Radio/>Live</span></div></div>
   <div className="matrixScroller"><table className="historyTable"><thead><tr><th>CT No.</th>{Array.from({length:capacity},(_,i)=><th key={i}>{i+1}</th>)}</tr></thead><tbody>{groups.map(([wt,row])=><tr key={wt}><td><div><b>WT-{String(wt).padStart(4,'0')}</b>{onArchive&&!history.length&&<button title="Archive this WT" onClick={()=>onArchive(wt)}><Archive/></button>}</div></td>{Array.from({length:capacity},(_,i)=>{const entry=row.get(i+1),sample=entry?.sample,result=entry?.datasetId===currentDatasetId?results.get(sample?.id||'')||entry?.result:entry?.result;
     const failedInspection=isInspectionError(result);
     const badge=lensStatusBadge(result,legendFor);
     const firstDefect=failedInspection?result?.defects?.[0]:badge.defect;
     const displayStatus=failedInspection?result?.status||'NOK':badge.status;
     const definition=failedInspection?inspectionErrorSymbol(legend):firstDefect?defectFor(firstDefect.name):symbolFor(displayStatus),style={'--legend-color':definition.color,backgroundColor:definition.color} as CSSProperties,label=failedInspection?`Inspection error: ${firstDefect?.name||'Unable to inspect image'}`:firstDefect?`${definition.label}: ${firstDefect.name}`:definition.label;return <td key={i}>{entry&&sample?<button onClick={()=>onHistoryPick?onHistoryPick(entry):onPick(sample.id)} aria-label={`WT ${wt} position ${i+1} ${label}`} title={`${label} · ${sample.category}`} className={`matrixDot ${displayStatus.toLowerCase()} ${firstDefect?'hasDefect':''} ${current===sample.id&&currentDatasetId===entry.datasetId?'selected':''}`}><span className="configuredSymbol" style={style}>{definition.symbol}</span></button>:<i className="matrixDot idle"><span className="configuredSymbol" style={style}>{definition.symbol}</span></i>}</td>})}</tr>)}</tbody></table></div>
   {/* <div className="matrixLegend"><span><i className="legendDot ok"/>OK</span><span><i className="legendDot nok"/>NOK</span><span><i className="legendDot warn"/>Warning</span><span><i className="legendDot idle"/>Not Inspected</span><b>{groups.length} WTs ({history.length||samples.length} Lenses)</b></div> */}
 </section>
});

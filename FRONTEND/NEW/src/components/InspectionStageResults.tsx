'use client';

import {failDefects} from '@/lib/inspection-display';

import {useId,useRef} from 'react';
import {ChartNoAxesCombined,X} from 'lucide-react';
import type {InspectionResult} from '@/types';
import type {PipelineExecution} from '@/lib/api';
import styles from './InspectionStageResults.module.css';

type StageName='detection'|'classification'|'rule-based';
type Verdict='OK'|'NOK'|'WARN';
type Measurements=Record<string,string|number>;

export interface InspectionStageSummary {
  name:StageName;
  title:string;
  execution:'executed'|'skipped'|'unrecorded';
  status?:Verdict;
  elapsedMs?:number;
  queueMs?:number;
  findings?:number;
  model?:string;
  configuredModel?:string;
  engine?:string;
  device?:string;
  fingerprint?:string;
  configurationState?:string;
  skipReason?:string;
}

export interface InspectionPipelineSummary {
  ordered:boolean;
  mode:PipelineExecution|'legacy';
  elapsedMs?:number;
  fingerprint?:string;
  stages:InspectionStageSummary[];
}

const titles:Record<StageName,string>={
  detection:'ML detection',classification:'Classification','rule-based':'HALCON rule-based',
};
const isStage=(value:string):value is StageName=>value==='detection'||value==='classification'||value==='rule-based';
const text=(value:string|number|undefined)=>typeof value==='string'&&value.trim()?value:undefined;
const number=(value:string|number|undefined)=>typeof value==='number'&&Number.isFinite(value)&&value>=0?value:undefined;
const verdict=(value:string|number|undefined):Verdict|undefined=>value==='OK'||value==='NOK'||value==='WARN'?value:undefined;
const filename=(value:string|undefined)=>value?.replace(/\\/g,'/').split('/').pop();
const fingerprint=(value:string|number|undefined)=>typeof value==='string'&&/^[a-f0-9]{64}$/i.test(value)?value:undefined;

/** Render persisted facts only; configured/skipped must never appear as loaded/OK. */
export function readInspectionStages(result:InspectionResult|null|undefined):InspectionPipelineSummary|null {
  const channel=result?.channels.find(item=>text(item.measurements.pipeline_order))
    ??result?.channels.find(item=>item.measurements.rule_based_status!==undefined||item.measurements.ml_status!==undefined)
    ??result?.channels[0];
  if(!channel)return null;
  const values:Measurements=channel.measurements;
  const ordered=!!text(values.pipeline_order);
  let order=(text(values.pipeline_order)||'').split(',').filter(isStage);
  if(!ordered){
    const mlStage:StageName=text(values.classification_model)||channel.engine.includes('classification')?'classification':'detection';
    if(verdict(values.rule_based_status))order.push('rule-based');
    if(verdict(values.ml_status))order.push(mlStage);
    if(!order.length){
      if(channel.engine.includes('classification'))order=['classification'];
      else if(channel.engine.includes('yolov8'))order=['detection'];
      else if(channel.engine.toLowerCase().includes('halcon'))order=['rule-based'];
    }
  }
  order=[...new Set(order)];
  if(!order.length)return null;
  const executed=(text(values.pipeline_executed)||'').split(',');
  const skipped=(text(values.pipeline_skipped)||'').split(',');
  const findings=failDefects(result);
  const stages=order.map((name):InspectionStageSummary=>{
    const legacyPrefix=name==='rule-based'?'rule_based':'ml';
    const status=verdict(values[`${name}_status`])
      ??(!ordered?verdict(values[`${legacyPrefix}_status`])??(order.length===1?channel.status:undefined):undefined);
    const execution=values[`${name}_execution`]==='skipped'||skipped.includes(name)?'skipped':
      values[`${name}_execution`]==='executed'||executed.includes(name)||(!ordered&&status)?'executed':'unrecorded';
    const recordedFindings=execution==='executed'&&number(values[`${name}_findings`])!==undefined;
    const stageFindings=recordedFindings?findings.filter(defect=>{
      if(defect.name.startsWith('Classification:'))return name==='classification';
      if(defect.name.startsWith('ML:'))return name==='detection';
      return name==='rule-based'&&defect.source_engine!=='ml';
    }).length:undefined;
    return {
      name,title:titles[name],execution,status:execution==='skipped'?undefined:status,
      elapsedMs:execution==='executed'?number(values[`${name}_ms`])??(!ordered?number(values[name==='rule-based'?'rule_based_ms':'ml_engine_ms']):undefined):undefined,
      queueMs:execution==='executed'?number(values[`${name}_queue_ms`])??(!ordered?number(values[name==='rule-based'?'rule_queue_ms':'ml_queue_ms']):undefined):undefined,
      findings:stageFindings,
      model:execution==='executed'?filename(text(values[`${name}_model`])??(name!=='rule-based'?text(values[name==='classification'?'classification_model':'ml_model']):undefined)):undefined,
      configuredModel:filename(text(values[`${name}_configured_model`])),
      engine:execution==='executed'?filename(text(values[`${name}_engine`])??(!ordered&&order.length===1?channel.engine:undefined)):undefined,
      device:execution==='executed'?text(values[`${name}_device`]):undefined,
      fingerprint:fingerprint(values[`${name}_configuration_sha256`]),
      configurationState:text(values[`${name}_configuration_state`]),
      skipReason:execution==='skipped'?text(values[`${name}_skip_reason`])??'Not run after an earlier stage returned NOK.':undefined,
    };
  });
  return {
    ordered,mode:ordered?(values.pipeline_execution==='filter'||values.pipeline_execution==='parallel'?values.pipeline_execution:'all'):'legacy',
    elapsedMs:number(values.pipeline_wall_ms)??number(values.combined_wall_ms),
    fingerprint:fingerprint(values.pipeline_configuration_sha256),stages,
  };
}

function timing(value:number){return `${value.toLocaleString(undefined,{minimumFractionDigits:1,maximumFractionDigits:1})} ms`}

export function InspectionStageResults({result,compact=false}:{result?:InspectionResult|null;compact?:boolean}){
  const summary=readInspectionStages(result);
  if(!summary)return null;
  return <section className={`${styles.panel} ${compact?styles.compact:''}`} aria-label="Inspection model results">
    <header className={styles.heading}>
      <div><small>{summary.ordered?'EXECUTION TRACE':'RECORDED RESULTS'}</small><h3>Inspection models</h3></div>
      <span>{summary.mode==='parallel'?'Parallel':summary.mode==='filter'?'Stop on NOK':summary.mode==='all'?'Run all':'Legacy inspection'}{summary.elapsedMs!==undefined&&<strong title="Total pipeline wall time, including stage queues and processing">{timing(summary.elapsedMs)}</strong>}</span>
    </header>
    <ol className={styles.stages}>
      {summary.stages.map((stage,index)=><li key={stage.name} className={styles.stage} data-state={stage.execution==='executed'?stage.status??'unrecorded':stage.execution}>
        <span className={styles.sequence} aria-label={summary.ordered&&summary.mode!=='parallel'?`Stage ${index+1}`:undefined}>{summary.ordered&&summary.mode!=='parallel'?index+1:'•'}</span>
        <div className={styles.stageBody}>
          <div className={styles.stageTitle}><strong>{stage.title}</strong><span className={styles.verdict}>{stage.execution==='skipped'?'Skipped':stage.status??'Not recorded'}</span></div>
          {stage.skipReason?<p className={styles.reason}>{stage.skipReason}</p>:<div className={styles.metrics}>
            {stage.elapsedMs!==undefined&&<span title="Stage execution time, including its preparation, preprocessing and inference">Stage <b>{timing(stage.elapsedMs)}</b></span>}
            {stage.queueMs!==undefined&&<span>Queue <b>{timing(stage.queueMs)}</b></span>}
            {stage.findings!==undefined&&<span>Fail findings <b>{stage.findings}</b></span>}
          </div>}
          {(stage.model||stage.configuredModel)&&<p className={styles.model} title={stage.model||stage.configuredModel}>{stage.model?'Model':'Configured'} <b>{stage.model||stage.configuredModel}</b>{stage.device&&<span>{stage.device}</span>}</p>}
        </div>
      </li>)}
    </ol>
    <details className={styles.trace}>
      <summary>Configuration traceability</summary>
      <p>Configuration fingerprints identify saved parameters, not model-file checksums or proof of a loaded model. Skipped stages were not inspected.</p>
      <dl>{summary.stages.map(stage=><div key={stage.name}><dt>{stage.title}{stage.engine&&<small>{stage.engine}</small>}</dt><dd>{stage.fingerprint?<code title={stage.fingerprint}>{stage.fingerprint}</code>:stage.configurationState==='model-mismatch'?'Reported model differs from configuration snapshot.':'Configuration fingerprint not recorded.'}</dd></div>)}</dl>
      {summary.fingerprint&&<p className={styles.pipelineFingerprint}>Pipeline configuration <code>{summary.fingerprint}</code></p>}
    </details>
  </section>;
}

/** Header-sized action: do not consume space from lens fields/defect controls. */
export function InspectionStageResultsButton({result}:{result?:InspectionResult|null}){
  const dialog=useRef<HTMLDialogElement>(null);
  const trigger=useRef<HTMLButtonElement>(null);
  const titleId=useId();
  if(!readInspectionStages(result))return null;
  return <>
    <button ref={trigger} type="button" className={styles.trigger} title="Model results and timings" aria-label="Open inspection model results and timings" onClick={()=>dialog.current?.showModal()}><ChartNoAxesCombined size={14}/></button>
    <dialog ref={dialog} className={styles.dialog} aria-labelledby={titleId} onClose={()=>trigger.current?.focus()} onClick={event=>{if(event.target===event.currentTarget)dialog.current?.close()}}>
      <div className={styles.dialogHeading}><div><small>CURRENT LENS</small><h2 id={titleId}>Model results &amp; timings</h2></div><button type="button" autoFocus aria-label="Close model results" onClick={()=>dialog.current?.close()}><X size={16}/></button></div>
      <div className={styles.dialogContent}><InspectionStageResults result={result} compact/></div>
    </dialog>
  </>;
}

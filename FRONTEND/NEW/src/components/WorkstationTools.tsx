'use client';

import {useCallback,useEffect,useRef,useState} from 'react';
import {Activity,ArrowRight,CheckCircle2,DatabaseBackup,Download,FileUp,FolderCheck,History,KeyRound,Layers3,Loader2,RefreshCw,Save,Search,Trash2,TriangleAlert} from 'lucide-react';
import type {MachineSettings} from '@/lib/api';
import {hasAdministratorAccess,hasServiceAccess} from '@/lib/permissions';
import {createMetadataBackup,downloadJson,executionLabel,exportHistoryCsv,stageLabel,workstationApi,type BackupValidation,type HistoryFilters,type HistoryPage,type PipelineRecipe,type RecipePreview,type RecipeDocument,type RetentionPreview,type WorkstationDiagnostics} from '@/lib/workstation';
import type {Role} from '@/types';
import {SettingsPagination,useShortSettingsViewport} from './SettingsPagination';
import '@/app/workstation-tools.css';

type Props={settings:MachineSettings;role:Role|undefined;editable:boolean;dirty:boolean;onActivated:(settings:MachineSettings)=>void};
type ToolTab='recipes'|'diagnostics'|'history'|'backup'|'account';
const HISTORY_PAGE_SIZE = 4;
const RETENTION_PAGE_SIZE = 8;
const message=(error:unknown)=>error instanceof Error?error.message:'Operation failed. Please try again.';

export function WorkstationTools(props:Props){
  const[tab,setTab]=useState<ToolTab>(hasServiceAccess(props.role)?'recipes':'diagnostics');
  const service=hasServiceAccess(props.role);
  const activeTab=tab==='recipes'&&!service?'diagnostics':tab;
  return <section className="workstationTools" aria-label="Workstation tools">
    <nav className="workstationToolTabs" aria-label="Workstation tools sections">
      {([{id:'recipes',label:'Pipeline recipes',Icon:Layers3},{id:'diagnostics',label:'Health & storage',Icon:Activity},{id:'history',label:'History & reports',Icon:History},{id:'backup',label:'Metadata backup',Icon:DatabaseBackup},{id:'account',label:'My password',Icon:KeyRound}] as const).map(({id,label,Icon})=><button key={id} type="button" disabled={id==='recipes'&&!service} title={id==='recipes'&&!service?'Service or Administrator access required':undefined} aria-pressed={activeTab===id} onClick={()=>setTab(id)}><Icon/>{label}</button>)}
    </nav>
    {activeTab==='recipes'?<RecipePanel {...props}/>:activeTab==='diagnostics'?<DiagnosticsPanel admin={hasAdministratorAccess(props.role)} editable={props.editable}/>:activeTab==='history'?<HistoryPanel/>:activeTab==='backup'?<BackupPanel admin={hasAdministratorAccess(props.role)} editable={props.editable}/>:<PasswordPanel/>}
  </section>;
}

function RecipePanel({settings,role,editable,dirty,onActivated}:Props){
  const[recipes,setRecipes]=useState<PipelineRecipe[]>([]);
  const[recipeOffset,setRecipeOffset]=useState(0);
  const recipePageSize = useShortSettingsViewport() ? 1 : 2;
  const[maximum,setMaximum]=useState(100);
  const[name,setName]=useState('');
  const[description,setDescription]=useState('');
  const[busy,setBusy]=useState('');
  const[error,setError]=useState('');
  const[notice,setNotice]=useState('');
  const[preview,setPreview]=useState<{id:string;value:RecipePreview}|null>(null);
  const[deleting,setDeleting]=useState<string|null>(null);
  const importer=useRef<HTMLInputElement>(null);
  const admin=hasAdministratorAccess(role);
  const mutable=admin&&editable&&!busy;
  const page = Math.min(Math.floor(recipeOffset / recipePageSize), Math.max(0, Math.ceil(recipes.length / recipePageSize) - 1));
  const previewRecipe = preview && recipes.find(recipe=>recipe.id===preview.id);
  const visibleRecipes = previewRecipe ? [previewRecipe] : recipes.slice(page * recipePageSize, (page + 1) * recipePageSize);
  const order=settings.inspection_pipeline|| (settings.inspection_model_type==='both'?[settings.ml_model_type||'detection','rule-based']:settings.inspection_model_type==='ml'?[settings.ml_model_type||'detection']:['rule-based']);
  const load=useCallback(async()=>{const value=await workstationApi.recipes();setRecipes(value.recipes);setMaximum(value.maximum)},[]);
  useEffect(()=>{let active=true;workstationApi.recipes().then(value=>{if(active){setRecipes(value.recipes);setMaximum(value.maximum)}}).catch(error=>{if(active)setError(message(error))});return()=>{active=false}},[]);
  async function run(label:string,operation:()=>Promise<void>){if(busy)return;setBusy(label);setError('');setNotice('');try{await operation()}catch(error){setError(message(error))}finally{setBusy('')}}
  async function importFile(file:File){
    if(file.size>32*1024)throw Error('Recipe must be a JSON file smaller than 32 KB.');
    const value:unknown=JSON.parse(await file.text());
    // The server performs strict schema validation; imports never supply machine paths or executable code.
    await workstationApi.importRecipe(value as RecipeDocument);await load();setNotice('Recipe imported. Activate it explicitly when ready.');
  }
  return <div className="workstationContent">
    <div className="workstationSectionHead"><div><h3>Pipeline recipes</h3><p>Save and reuse model order and execution settings.</p></div><button type="button" disabled={!!busy} onClick={()=>void run('Refreshing',load)} aria-label="Refresh recipes"><RefreshCw/></button></div>
    <div className="workstationSequence" aria-label="Saved station sequence">{order.map((stage,index)=><span key={stage}>{settings.pipeline_execution!=='parallel'&&<>{index>0&&<ArrowRight/>}<b>{index+1}</b></>}{stageLabel(stage)}{stage==='detection'&&<small>{settings.detection_profile==='tiled'?'Tiled':'Full image'}</small>}</span>)}<em>{executionLabel(settings.pipeline_execution||'all')}</em></div>
    {dirty&&<p className="workstationWarning"><TriangleAlert/>Apply or discard your Settings edits before saving or activating a recipe.</p>}
    <div className="workstationRecipeLayout">
      <section className="workstationRecipeEditor" aria-label="Save or import recipes">
        <h4 className="workstationSubheading">Save or import a recipe</h4>
        <div className="workstationRecipeForm">
          <label>Recipe name<input value={name} maxLength={80} placeholder="e.g. Production · ML then HALCON" disabled={!mutable} onChange={event=>setName(event.target.value)}/></label>
          <label>Note (optional)<input value={description} maxLength={300} placeholder="When to use this sequence" disabled={!mutable} onChange={event=>setDescription(event.target.value)}/></label>
          <div className="workstationRecipeFormActions">
            <button type="button" className="workstationPrimary" disabled={!mutable||dirty||!name.trim()||recipes.length>=maximum} onClick={()=>void run('Saving recipe',async()=>{await workstationApi.snapshotRecipe({name:name.trim(),description:description.trim(),pipeline:{inspection_pipeline:order,pipeline_execution:settings.pipeline_execution||'all',detection_profile:settings.detection_profile||'standard'}});setName('');setDescription('');await load();setNotice('Current inspection recipe saved.')})}><Save/>Save current</button>
            <button type="button" disabled={!mutable} onClick={()=>importer.current?.click()}><FileUp/>Import JSON</button>
          </div>
          <input ref={importer} type="file" accept="application/json,.json" hidden onChange={event=>{const file=event.target.files?.[0];event.target.value='';if(file)void run('Importing',()=>importFile(file))}}/>
        </div>
        {!admin&&<p className="workstationHint">An Administrator can save, import, delete and activate recipes.</p>}
      </section>
      <div className="workstationRecipeList">
        <h4 className="workstationSubheading">Saved recipes <span>{recipes.length} / {maximum}</span></h4>
        {!recipes.length&&!error?<div className="workstationEmpty"><Layers3/><b>No recipes saved yet</b><span>Apply a sequence, then select Save current.</span></div>:visibleRecipes.map(recipe=><article key={recipe.id} className="workstationRecipe">
          <div><h4>{recipe.name}</h4>{recipe.description&&<p>{recipe.description}</p>}<div className="workstationRecipeStages">{recipe.pipeline.inspection_pipeline.map((stage,index)=><span key={stage}>{recipe.pipeline.pipeline_execution!=='parallel'&&`${index+1}. `}{stageLabel(stage)}</span>)}<em>{executionLabel(recipe.pipeline.pipeline_execution)}</em></div><small>Saved {new Date(recipe.created_at).toLocaleString()} · {recipe.created_by}</small></div>
          <div className="workstationRecipeActions"><button type="button" className="workstationPrimary" disabled={!!busy} onClick={()=>void run('Previewing',async()=>{setPreview({id:recipe.id,value:await workstationApi.previewRecipe(recipe.id)})})}>Preview</button><button type="button" disabled={!!busy} aria-label={`Export ${recipe.name}`} onClick={()=>void run('Exporting',async()=>downloadJson(await workstationApi.exportRecipe(recipe.id),`inspection-recipe-${recipe.id}.json`))}><Download/></button><button type="button" disabled={!mutable} aria-label={`Delete ${recipe.name}`} onClick={()=>setDeleting(recipe.id)}><Trash2/></button></div>
          {preview?.id===recipe.id&&<div className="workstationDeleteConfirm">
            <span>Current: {preview.value.current_order.map(stageLabel).join(' → ')} ({preview.value.current_policy})</span>
            <span>Recipe: {preview.value.recipe_order.map(stageLabel).join(' → ')} ({preview.value.recipe_policy})</span>
            {Object.entries(preview.value.models).map(([model,fields])=><details key={model}><summary>{stageLabel(model)} · {Object.keys(fields).length} changes</summary>{Object.entries(fields).map(([key,change])=><p key={key}>{key}: {JSON.stringify(change.previous)} → {JSON.stringify(change.next)}</p>)}</details>)}
            {preview.value.cameras.map(camera=><span key={camera.camera}>{camera.camera}: {Object.entries(camera.next).map(([key,value])=>`${key} ${camera.previous[key]} → ${value}`).join(', ')}</span>)}
            <button type="button" disabled={!mutable||dirty} onClick={()=>void run('Activating',async()=>{const saved=await workstationApi.activateRecipe(recipe.id);onActivated(saved);setPreview(null);setNotice(`${recipe.name} activated.`)})}>Activate recipe</button>
            <button type="button" onClick={()=>setPreview(null)}>Close preview</button>
          </div>}
          {deleting===recipe.id&&<div className="workstationDeleteConfirm"><span>Delete this saved recipe? The active station sequence stays unchanged.</span><button type="button" disabled={!mutable} onClick={()=>void run('Deleting',async()=>{await workstationApi.deleteRecipe(recipe.id);setDeleting(null);await load();setNotice('Recipe deleted. Active station settings are unchanged.')})}>Delete recipe</button><button type="button" onClick={()=>setDeleting(null)}>Keep</button></div>}
        </article>)}
        {!previewRecipe&&<SettingsPagination page={page} pageSize={recipePageSize} total={recipes.length} onPage={index=>setRecipeOffset(index*recipePageSize)} label="Recipe pages" disabled={!!busy} />}
      </div>
    </div>
    <ToolStatus busy={busy} error={error} notice={notice}/>
  </div>;
}

function DiagnosticsPanel({admin,editable}:{admin:boolean;editable:boolean}){
  const[data,setData]=useState<WorkstationDiagnostics|null>(null);
  const[error,setError]=useState('');
  const[busy,setBusy]=useState(false);
  const[auto,setAuto]=useState(true);
  const[section,setSection]=useState<'overview'|'models'|'workers'|'storage'|'retention'>('overview');
  const activeSection = section==='retention'&&!editable ? 'overview' : section;
  const[checkingStorage,setCheckingStorage]=useState(false);
  const[storageNotice,setStorageNotice]=useState('');
  const[retrying,setRetrying]=useState(false);
  const mounted=useRef(true);
  const pending=useRef(false);
  const refresh=useCallback(async()=>{if(pending.current)return;pending.current=true;setBusy(true);try{const value=await workstationApi.diagnostics();if(mounted.current){setData(value);setError('')}}catch(error){if(mounted.current)setError(message(error))}finally{pending.current=false;if(mounted.current)setBusy(false)}},[]);
  useEffect(()=>{mounted.current=true;void refresh();const timer=window.setInterval(()=>{if(auto&&document.visibilityState==='visible')void refresh()},5000);return()=>{mounted.current=false;window.clearInterval(timer)}},[refresh,auto]);
  const bytes=(value:number|null)=>value===null?'Unavailable':`${(value/1024**3).toFixed(1)} GB`;
  async function checkStorage(){if(checkingStorage)return;setCheckingStorage(true);setStorageNotice('');try{const result=await workstationApi.checkStorage();if(mounted.current){setData(current=>current?{...current,storage:result.storage}:current);setStorageNotice(result.storage.every(row=>row.write_tested&&row.writable)?'Write checks passed. Temporary test files were removed.':'Review storage checks below.');setError('')}}catch(error){if(mounted.current)setError(message(error))}finally{if(mounted.current)setCheckingStorage(false)}}
  async function retryRecordings(){if(retrying)return;setRetrying(true);setStorageNotice('');try{const value=await workstationApi.retryRecordings();if(mounted.current){setStorageNotice(`${value.retried_lenses} failed recording(s) queued for retry at their original destinations.`);await refresh()}}catch(error){if(mounted.current)setError(message(error))}finally{if(mounted.current)setRetrying(false)}}
  return <div className="workstationContent">
    <div className="workstationSectionHead"><div><h3>Workstation health</h3><p>Readiness checks for models, cameras, recording and storage.</p></div><div className="workstationInlineActions"><label><input type="checkbox" checked={auto} onChange={event=>setAuto(event.target.checked)}/>Live · 5s</label><button type="button" disabled={busy} aria-label="Refresh diagnostics" onClick={()=>void refresh()}><RefreshCw className={busy?'workstationSpin':''}/></button>{admin&&<a href={workstationApi.diagnosticBundleUrl()} download><Download/>Support bundle</a>}</div></div>
    {error&&<p className="workstationError" role="alert">{error} {data?'Last successful snapshot shown below.':''}</p>}
    {!data?<div className="workstationEmpty"><Activity/><span>{busy?'Checking workstation…':'No diagnostics available.'}</span></div>:<>
      <nav className="workstationDetailTabs" aria-label="Diagnostic sections">
        {([{id:'overview',label:'Overview'},{id:'models',label:'Models'},{id:'workers',label:'Workers'},{id:'storage',label:'Storage'},{id:'retention',label:'Retention'}] as const)
          .filter(item=>item.id!=='retention'||editable)
          .map(item=><button key={item.id} type="button" aria-pressed={activeSection===item.id} onClick={()=>setSection(item.id)}>{item.label}</button>)}
      </nav>
      {storageNotice&&<p className="workstationHint" role="status">{storageNotice}</p>}
      {activeSection==='overview'&&<><div className="workstationMetrics"><Metric label="Inference" value={`${data.inference.active_frames} active`} detail={data.inference.cleanup_error?'Cleanup error · inspection blocked':data.inference.resetting?'Resetting workers':'Ordered lens transactions'}/><Metric label="Recording backlog" value={`${data.recording.pending_lenses} lenses`} detail={`${data.recording.failed_lenses} failed · ${data.recording.active?'accepting frames':'not accepting frames'}`}/><Metric label="Saved" value={`${data.recording.saved_lenses} lenses`} detail={`${data.recording.saved_images} images · queue ${data.recording.queue_available?'available':'unavailable'}`}/><Metric label="Cameras" value={`${data.hardware.camera_connections} connected`} detail={data.hardware.production_trigger_ready?'Trigger ready':data.hardware.acquisition_mode}/></div>
      {data.recording.failed_lenses>0&&<div className="workstationWarning"><TriangleAlert/><span>Fix the recording destination before retrying. Accepted frames keep their original destination.</span><button type="button" disabled={!editable||retrying||data.inference.active_frames>0} onClick={()=>void retryRecordings()}>{retrying?'Requeuing…':'Retry failed recordings'}</button></div>}
      {data.warnings.length>0&&<details className="workstationWarnings"><summary>{data.warnings.length} workstation warning(s)</summary>{data.warnings.map((warning,index)=><p key={index}><TriangleAlert/>{warning}</p>)}</details>}
      </>}
      {activeSection==='models'&&<>
      <h4 className="workstationSubheading">Model configuration <span>Readiness, not loaded state</span></h4>
      <div className="workstationModelHealth">{data.pipeline.stages.map(stage=><article key={stage.model}><div><b>{stageLabel(stage.model)}</b><span className={`workstationBadge is-${stage.status}`}>{stage.status==='ready'?'Configured':stage.status==='unverified'?'Unverified':'Needs attention'}</span></div><p>{stage.message}</p><small>{stage.selected?'Selected':'Not selected'} · {stage.channels.join(', ')||'—'}{stage.device?` · ${stage.device}`:''}</small></article>)}</div>
      </>}
      {activeSection==='workers'&&<><h4 className="workstationSubheading">Inference workers <span>Measured execution / queue wait</span></h4>
      <div className="workstationWorkerGrid">{Object.entries(data.inference.lanes).map(([name,lane])=><article key={name}><b>{stageLabel(name)}</b><strong>{Number(lane.last_execution_ms||0).toFixed(1)} <small>ms</small></strong><p>{lane.running} running · {lane.queued} queued · {lane.waiting} waiting</p><small>{Number(lane.last_queue_ms||0).toFixed(1)} ms wait · {lane.completed} completed · {lane.failed} failed</small></article>)}</div>
      </>}
      {activeSection==='storage'&&<><h4 className="workstationSubheading">Storage destinations <button type="button" disabled={!editable||checkingStorage} onClick={()=>void checkStorage()}><FolderCheck/>{checkingStorage?'Checking…':'Test write access'}</button></h4>
      <div className="workstationStorageList">{data.storage.map(storage=><article key={storage.purpose}><FolderCheck/><div><b>{storage.purpose}</b><code title={storage.path}>{storage.path}</code><p>{storage.message}</p></div><div><strong>{bytes(storage.free_bytes)} free</strong><span className={`workstationBadge is-${storage.status}`}>{storage.status}</span></div></article>)}</div>
      </>}
      {editable&&<div hidden={activeSection!=='retention'}><RetentionPanel/></div>}
      <p className="workstationHint">{data.application.service} {data.application.backend_version} · {data.application.platform} {data.application.architecture} · Updated {new Date(data.generated_at).toLocaleTimeString()}{editable?' · Setup mode':''}. Support bundles exclude raw logs, images, accounts, licences and machine paths.</p>
    </>}
  </div>;
}

function Metric({label,value,detail}:{label:string;value:string;detail?:string}){return <article><small>{label}</small><strong>{value}</strong>{detail&&<span>{detail}</span>}</article>}

function RetentionPanel(){
  const[days,setDays]=useState('30');const[data,setData]=useState<RetentionPreview|null>(null);const[busy,setBusy]=useState(false);const[error,setError]=useState('');
  const[page,setPage]=useState(0);
  const valid=Number.isInteger(Number(days))&&Number(days)>=1&&Number(days)<=3650;
  async function preview(){if(busy||!valid)return;setBusy(true);setError('');try{setData(await workstationApi.retentionPreview(Number(days)));setPage(0)}catch(error){setError(message(error))}finally{setBusy(false)}}
  return <section className="workstationRetention" aria-label="History retention preview"><div className="workstationSectionHead"><div><h4 className="workstationSubheading">Retention planning · preview only</h4><p>Review older datasets before planning a backup or cleanup. No files are deleted.</p></div><div className="workstationInlineActions"><label>Older than (days)<input type="number" min="1" max="3650" step="1" value={days} onChange={event=>setDays(event.target.value)}/></label><button type="button" disabled={!valid||busy} onClick={()=>void preview()}>{busy?'Checking…':'Preview older data'}</button></div></div>{error&&<p className="workstationError" role="alert">{error}</p>}{data&&<><p className="workstationHint">{data.dataset_count} dataset(s) · {(data.managed_bytes/1024**2).toFixed(1)} MB managed data · before {new Date(data.cutoff).toLocaleDateString()}.</p>{data.invalid_catalogs>0&&<p className="workstationWarning">{data.invalid_catalogs} unreadable catalog(s) excluded.</p>}<div className="workstationRetentionItems">{data.eligible.slice(page * RETENTION_PAGE_SIZE, (page + 1) * RETENTION_PAGE_SIZE).map(item=><span key={item.dataset_id} title={`${item.sample_count} lenses · ${item.result_count} results`}>{item.dataset_id}<b>{item.sample_count} lenses</b></span>)}</div><SettingsPagination page={page} pageSize={RETENTION_PAGE_SIZE} total={data.eligible.length} onPage={setPage} label="Retention result pages" />{data.warnings.map((warning,index)=><p key={index} className="workstationHint">{warning}</p>)}</>}</section>;
}

function HistoryPanel(){
  const[data,setData]=useState<HistoryPage|null>(null);const[busy,setBusy]=useState(false);const[error,setError]=useState('');
  const[exporting,setExporting]=useState(false);
  const[view,setView]=useState<'results'|'filters'|'classes'>('results');
  const[filters,setFilters]=useState({dataset_id:'',status:'',defect:'',engine:'',since:'',until:'',wt_index:''});
  const[applied,setApplied]=useState<HistoryFilters>({limit:HISTORY_PAGE_SIZE,offset:0});
  const serial=useRef(0);
  const search=useCallback(async(query:HistoryFilters)=>{const request=++serial.current;setBusy(true);setError('');try{const value=await workstationApi.history(query);if(request===serial.current){setData(value);setApplied(query)}}catch(error){if(request===serial.current)setError(message(error))}finally{if(request===serial.current)setBusy(false)}},[]);
  useEffect(()=>{void search({limit:HISTORY_PAGE_SIZE,offset:0});return()=>{serial.current++}},[search]);
  function submit(){const query:HistoryFilters={limit:HISTORY_PAGE_SIZE,offset:0};if(filters.dataset_id.trim())query.dataset_id=filters.dataset_id.trim();if(filters.status)query.status=filters.status as HistoryFilters['status'];if(filters.defect.trim())query.defect=filters.defect.trim();if(filters.engine.trim())query.engine=filters.engine.trim();if(filters.wt_index)query.wt_index=Number(filters.wt_index);if(filters.since)query.since=new Date(filters.since).toISOString();if(filters.until)query.until=new Date(filters.until).toISOString();setView('results');void search(query)}
  const summary=data?.summary;
  return <div className="workstationContent"><div className="workstationSectionHead"><div><h3>Inspection history</h3><p>Recorded results and defect totals for the applied filters.</p></div>{data&&<button type="button" disabled={busy||exporting} onClick={()=>{setExporting(true);setError('');void exportHistoryCsv(applied).catch(error=>setError(message(error))).finally(()=>setExporting(false))}}><Download/>{exporting?'Exporting…':'Export matching CSV'}</button>}</div>
    <nav className="workstationDetailTabs" aria-label="Inspection history views">
      {([{id:'results',label:'Results'},{id:'filters',label:'Filters'},{id:'classes',label:'Defect counts'}] as const)
        .map(item=><button key={item.id} type="button" aria-pressed={view===item.id} onClick={()=>setView(item.id)}>{item.label}</button>)}
    </nav>
    {view==='filters'&&<div className="workstationHistoryFilters">
      <label>Dataset ID<input value={filters.dataset_id} placeholder="All datasets" onChange={event=>setFilters(value=>({...value,dataset_id:event.target.value}))}/></label>
      <label>Result<select value={filters.status} onChange={event=>setFilters(value=>({...value,status:event.target.value}))}><option value="">All results</option><option>OK</option><option>NOK</option><option>WARN</option></select></label>
      <label>Defect class<input value={filters.defect} placeholder="Any class" onChange={event=>setFilters(value=>({...value,defect:event.target.value}))}/></label>
      <label>Engine<input value={filters.engine} placeholder="Any engine" onChange={event=>setFilters(value=>({...value,engine:event.target.value}))}/></label>
      <label>From<input type="datetime-local" value={filters.since} onChange={event=>setFilters(value=>({...value,since:event.target.value}))}/></label>
      <label>To<input type="datetime-local" value={filters.until} onChange={event=>setFilters(value=>({...value,until:event.target.value}))}/></label>
      <label>WT number<input type="number" min="1" step="1" value={filters.wt_index} placeholder="All trays" onChange={event=>setFilters(value=>({...value,wt_index:event.target.value}))}/></label>
      <div className="workstationInlineActions"><button type="button" className="workstationPrimary" disabled={busy} onClick={submit}><Search/>Search</button><button type="button" disabled={busy} onClick={()=>{setFilters({dataset_id:'',status:'',defect:'',engine:'',since:'',until:'',wt_index:''});void search({limit:HISTORY_PAGE_SIZE,offset:0})}}>Reset</button></div>
    </div>}
    {error&&<p role="alert" className="workstationError">{error}</p>}
    {view==='results'&&summary&&<><div className="workstationMetrics"><Metric label="Inspected" value={String(summary.inspected)}/><Metric label="OK" value={String(summary.ok)}/><Metric label="NOK" value={String(summary.nok)}/><Metric label="WARN" value={String(summary.warn)}/></div>
      {(summary.invalid_rows>0||summary.pending_rows>0||summary.unreadable_files>0)&&<p className="workstationWarning"><TriangleAlert/>History is incomplete: {summary.invalid_rows} invalid rows, {summary.pending_rows} unfinished rows, {summary.unreadable_files} unreadable files. These are not counted as OK.</p>}
    </>}
    {view==='classes'&&summary&&<div className="workstationDefectCounts" aria-label="Defect occurrence counts">
      {Object.entries(summary.defect_counts).sort((a,b)=>b[1]-a[1]).map(([name,count])=><span key={name}>{name}<b>{count}</b></span>)}
      {!Object.keys(summary.defect_counts).length&&<p className="workstationHint">No defects in the matching results.</p>}
    </div>}
    {view==='results'&&<>
      <div className="workstationHistoryTable" aria-busy={busy}>
        <table role="table">
          <caption className="sr-only">Recorded lens inspection results</caption>
          <thead role="rowgroup">
            <tr role="row"><th role="columnheader" scope="col">Time / lens</th><th role="columnheader" scope="col">WT · position</th><th role="columnheader" scope="col">Result</th><th role="columnheader" scope="col">Defect classes</th><th role="columnheader" scope="col">Engine / time</th></tr>
          </thead>
          <tbody role="rowgroup">
            {data?.items.map((item,index)=><tr key={`${item.dataset_id}-${item.sample_id}-${item.created_at}-${index}`} role="row">
              <td role="cell" data-label="Time / lens"><b>{new Date(item.created_at).toLocaleString()}</b><small title={item.sample_id}>{item.sample_id}</small><small title={item.dataset_id}>{item.dataset_id}</small></td>
              <td role="cell" data-label="WT · position">WT {item.wt_index} · P{item.position}</td>
              <td role="cell" data-label="Result"><span className={`workstationBadge ${item.status==='OK'?'is-ready':item.status==='NOK'?'is-error':''}`}>{item.status}</span></td>
              <td role="cell" data-label="Defect classes">{item.defect_names.join(', ')||'—'}</td>
              <td role="cell" data-label="Engine / time">{item.engines.join(', ')||'—'}<small>{item.elapsed_ms===null?'—':`${item.elapsed_ms.toFixed(2)} ms`}</small></td>
            </tr>)}
          </tbody>
        </table>
        {!busy&&data?.items.length===0&&<div className="workstationEmpty"><History/><span>No results match these filters.</span></div>}
      </div>
      {data&&<div className="workstationHistoryPages"><span>{data.total?`${data.offset+1}–${Math.min(data.offset+data.items.length,data.total)} of ${data.total}`:'0 results'}</span><button type="button" disabled={busy||data.offset===0} onClick={()=>void search({...applied,offset:Math.max(0,data.offset-data.limit)})}>Previous</button><button type="button" disabled={busy||data.offset+data.items.length>=data.total} onClick={()=>void search({...applied,offset:data.offset+data.limit})}>Next</button></div>}
    </>}
    {busy&&<p className="workstationHint" role="status">Reading inspection history…</p>}
  </div>;
}

function PasswordPanel(){
  const[current,setCurrent]=useState('');const[next,setNext]=useState('');const[confirm,setConfirm]=useState('');
  const[busy,setBusy]=useState(false);const[error,setError]=useState('');const[notice,setNotice]=useState('');
  const valid=next.length>=8&&next.length<=128&&/[A-Z]/.test(next)&&/[a-z]/.test(next)&&/\d/.test(next)&&/[^A-Za-z0-9]/.test(next);
  async function change(){if(busy||!valid||next!==confirm||!current)return;setBusy(true);setError('');setNotice('');try{await workstationApi.changePassword(current,next);setCurrent('');setNext('');setConfirm('');setNotice('Password changed. Other sessions have been signed out.')}catch(error){setError(message(error))}finally{setBusy(false)}}
  return <div className="workstationContent workstationAccount"><div className="workstationSectionHead"><div><h3>Change your password</h3></div><KeyRound/></div><div className="workstationPasswordFields"><label>Current password<input type="password" autoComplete="current-password" value={current} maxLength={128} disabled={busy} onChange={event=>setCurrent(event.target.value)}/></label><label>New password<input type="password" autoComplete="new-password" value={next} maxLength={128} disabled={busy} onChange={event=>setNext(event.target.value)}/></label><label>Confirm new password<input type="password" autoComplete="new-password" value={confirm} maxLength={128} disabled={busy} onChange={event=>setConfirm(event.target.value)}/></label><p className="workstationHint">8–128 characters, including uppercase, lowercase, a number and a special symbol. Choose a different password from your current one.</p>{confirm&&confirm!==next&&<p className="workstationError">Passwords do not match.</p>}<button type="button" className="workstationPrimary" disabled={busy||!current||!valid||next!==confirm||next===current} onClick={()=>void change()}><KeyRound/>Change password</button></div><ToolStatus busy={busy?'Changing password':''} error={error} notice={notice}/></div>;
}

function BackupPanel({admin,editable}:{admin:boolean;editable:boolean}){
  const[busy,setBusy]=useState('');const[error,setError]=useState('');const[notice,setNotice]=useState('');const[validation,setValidation]=useState<BackupValidation|null>(null);
  const upload=useRef<HTMLInputElement>(null);
  async function run(label:string,operation:()=>Promise<void>){if(busy)return;setBusy(label);setError('');setNotice('');try{await operation()}catch(error){setError(message(error))}finally{setBusy('')}}
  return <div className="workstationContent"><div className="workstationSectionHead"><div><h3>Metadata backup</h3><p>Back up account records, workstation settings and inspection history metadata. The ZIP contains password hashes.</p></div><DatabaseBackup/></div>
    <details className="workstationWarnings"><summary>Backup scope and validation</summary><p><TriangleAlert/>Raw images, previews, recordings, model weights, HALCON runtimes and licences are excluded. Back up image storage separately.</p><p><CheckCircle2/>Validation checks package integrity. It does not restore files or verify referenced images.</p></details>
    <div className="workstationBackupActions"><article><DatabaseBackup/><h4>Create metadata backup</h4><p>Stop inspection, uploads and recording first. The ZIP is saved under Backups and downloaded here.</p><button type="button" className="workstationPrimary" disabled={!admin||!editable||!!busy} onClick={()=>void run('Creating backup',async()=>{await createMetadataBackup();setNotice('Metadata backup created. Keep this private ZIP in a secure location.')})}><Download/>Create and download</button></article><article><FolderCheck/><h4>Check a backup package</h4><p>Verify package structure, checksums and database integrity.</p><button type="button" disabled={!admin||!!busy} onClick={()=>upload.current?.click()}><FileUp/>Select backup ZIP</button><input ref={upload} type="file" accept="application/zip,.zip" hidden onChange={event=>{const file=event.target.files?.[0];event.target.value='';if(file)void run('Validating backup',async()=>{setValidation(null);if(file.size>128*1024*1024)throw Error('Backup ZIP must be no larger than 128 MB.');setValidation(await workstationApi.validateBackup(file));setNotice('Package checks passed. No data was restored.')})}}/></article></div>
    {!admin&&<p className="workstationHint">Administrator access is required for private metadata backups.</p>}
    {validation&&<div className="workstationBackupValidation"><h4><CheckCircle2/>Package verified</h4><dl><div><dt>Created</dt><dd>{new Date(validation.created_at).toLocaleString()}</dd></div><div><dt>Files</dt><dd>{validation.file_count}</dd></div><div><dt>Expanded size</dt><dd>{(validation.total_bytes/1024**2).toFixed(2)} MB</dd></div><div><dt>Accounts / history</dt><dd>{validation.contains_accounts?'Included':'Not included'} / {validation.contains_history?'Included':'Not included'}</dd></div></dl>{validation.warnings.map((warning,index)=><p className="workstationHint" key={index}>{warning}</p>)}</div>}
    <ToolStatus busy={busy} error={error} notice={notice}/>
  </div>;
}

function ToolStatus({busy,error,notice}:{busy:string;error:string;notice:string}){return <div className={`workstationStatus ${error?'is-error':''}`} role="status" aria-live="polite">{busy?<><Loader2 className="workstationSpin"/>{busy}…</>:error||notice&&<><CheckCircle2/>{notice}</>}</div>}

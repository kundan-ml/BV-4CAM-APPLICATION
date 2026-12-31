'use client';

import {useCallback,useEffect,useRef,useState} from 'react';
import {useRouter} from 'next/navigation';
import {Activity,BrainCircuit,Cable,Clock3,Database,FolderOpen,HardDrive,Layers3,Loader2,Network,Play,Save,ScanLine,Settings2,X} from 'lucide-react';
import {api,type MachineSettings,type PipelineExecution} from '@/lib/api';
import {hardwareApi} from '@/lib/hardware';
import type {DefectOverlayOverlap,SystemInfo} from '@/types';
import {hasServiceAccess} from '@/lib/permissions';
import {MLConfigurationEditor} from './MLConfigurationEditor';
import {HardwarePanel} from './HardwarePanel';
import {WorkstationTools} from './WorkstationTools';
import {BackendFolderPicker} from './FilterPickerDialog';
import type {DetectionProfile,MLConfigurationType,MLModelType} from '@/lib/ml-model-settings';
import '@/app/settings-workspace.css';
import '@/app/settings-manual.css';

/** Keep the complete backend object when saving: PUT /system/settings replaces it. */
type SystemSettingsPayload=MachineSettings;

const inspectionModels = [
  {value:'rule-based',label:'Rule-based',detail:'HALCON rules and measurements',Icon:ScanLine},
  {value:'detection',label:'ML Detection',detail:'YOLO bounding-box detection',Icon:BrainCircuit},
  {value:'classification',label:'Classification',detail:'TensorFlow lens classification',Icon:Layers3},
] as const;

const outputLocations = [
  ['Inspection Images','Inspection outputs grouped by defect class'],
  ['Image Storage','Recorded originals and annotated images'],
  ['Snapshots','Lens snapshots for review and Focus'],
  ['Downloads','Exported archives'],
] as const;

const detectionMethods = [
  {value:'standard',label:'Without tiling',detail:'Full image'},
  {value:'tiled',label:'With tiling',detail:'Four overlapping crops'},
] as const;

type SettingsDraft={
  inspection_pipeline:('detection'|'classification'|'rule-based')[];
  pipeline_execution:PipelineExecution;
  defect_overlay_overlap:DefectOverlayOverlap;
  inspection_model_type:'rule-based'|'ml'|'both';
  ml_model_type:MLModelType;
  detection_profile:DetectionProfile;
  plc_ams_net_id:string;
  plc_port:string;
  triggerbox_ip:string;
  autologoff_minutes:string;
  output_directory:string;
  csv_memory_interval_minutes:string;
  csv_memory_enabled:boolean;
  csv_retention_minutes:string;
  image_format:'BMP'|'TIF';
  camera_trigger_pulse_distance_ms:string;
  image_processing_timeout_ms:string;
};

function toDraft(settings:SystemSettingsPayload):SettingsDraft{
  return {
    inspection_pipeline:settings.inspection_pipeline|| (settings.inspection_model_type==='both'?[settings.ml_model_type||'detection','rule-based']:settings.inspection_model_type==='ml'?[settings.ml_model_type||'detection']:['rule-based']),
    pipeline_execution:settings.pipeline_execution||'all',
    defect_overlay_overlap:settings.defect_overlay_overlap??'show-both',
    inspection_model_type:settings.inspection_model_type||'rule-based',
    ml_model_type:settings.ml_model_type||'detection',
    detection_profile:settings.detection_profile||'standard',
    plc_ams_net_id:settings.plc_ams_net_id,
    plc_port:String(settings.plc_port),
    triggerbox_ip:settings.triggerbox_ip,
    autologoff_minutes:String(settings.autologoff_minutes),
    output_directory:settings.output_directory||'',
    csv_memory_interval_minutes:String(settings.csv_memory_interval_minutes),
    csv_memory_enabled:settings.csv_memory_enabled,
    csv_retention_minutes:String(settings.csv_retention_minutes),
    image_format:settings.image_format||'BMP',
    camera_trigger_pulse_distance_ms:String(settings.camera_trigger_pulse_distance_ms??150),
    image_processing_timeout_ms:String(settings.image_processing_timeout_ms??2500),
  };
}

function validWholeNumber(value:string,min:number,max?:number){
  const number=Number(value);
  return value.trim()!==''&&Number.isInteger(number)&&number>=min&&(max===undefined||number<=max);
}

function validDottedAddress(value:string,partCount:number){
  const parts=value.trim().split('.');
  return parts.length===partCount&&parts.every(part=>/^\d{1,3}$/.test(part)&&Number(part)<=255);
}

function validate(draft:SettingsDraft,original:SettingsDraft):string|null{
  if(!draft.inspection_pipeline.length)return 'Select at least one inspection model.';
  if(!draft.plc_ams_net_id.trim())return 'Enter the PLC AMS-Net ID.';
  if(draft.plc_ams_net_id!==original.plc_ams_net_id&&!validDottedAddress(draft.plc_ams_net_id,6))return 'PLC AMS-Net ID must contain six numbers from 0 to 255.';
  if(!validWholeNumber(draft.plc_port,1,65535))return 'PLC port must be from 1 to 65535.';
  if(!draft.triggerbox_ip.trim())return 'Enter the trigger box IP address.';
  if(draft.triggerbox_ip!==original.triggerbox_ip&&!validDottedAddress(draft.triggerbox_ip,4))return 'Trigger box IP must contain four numbers from 0 to 255.';
  if(!validWholeNumber(draft.autologoff_minutes,1,120))return 'Auto-logoff must be from 1 to 120 minutes.';
  if(!validWholeNumber(draft.csv_memory_interval_minutes,1,1440))return 'CSV interval must be from 1 to 1440 minutes.';
  if(!validWholeNumber(draft.csv_retention_minutes,0))return 'CSV delete-after must be zero or more minutes.';
  if(!validWholeNumber(draft.camera_trigger_pulse_distance_ms,1))return 'Trigger spacing must be a positive whole number of milliseconds.';
  if(!validWholeNumber(draft.image_processing_timeout_ms,1))return 'Processing timeout must be a positive whole number of milliseconds.';
  return null;
}

export function SettingsWorkspace({onClose}:{onClose:()=>void}){
  const router=useRouter();
  const[system,setSystem]=useState<SystemInfo|null>(null);
  const[statusUnavailable,setStatusUnavailable]=useState(false);
  const[settings,setSettings]=useState<SystemSettingsPayload|null>(null);
  const[draft,setDraft]=useState<SettingsDraft|null>(null);
  const[original,setOriginal]=useState<SettingsDraft|null>(null);
  const[loading,setLoading]=useState(true);
  const[saving,setSaving]=useState(false);
  const[error,setError]=useState('');
  const[notice,setNotice]=useState('');
  const[tab,setTab]=useState<'general'|'timing'|'inspection'|'hardware'|'tools'>('general');
  const[configurationModel,setConfigurationModel]=useState<MLConfigurationType|null>(null);
  const configOpen=configurationModel!==null;
  const[hardwareAutomaticBlock,setHardwareAutomaticBlock]=useState('');
  const[folderPicker,setFolderPicker]=useState(false);
  const[folders,setFolders]=useState<Awaited<ReturnType<typeof api.localFolders>>|null>(null);
  const[folderBusy,setFolderBusy]=useState(false);
  const[folderError,setFolderError]=useState('');
  const dialogRef=useRef<HTMLElement>(null);
  const closeRef=useRef<HTMLButtonElement>(null);
  const openerRef=useRef<HTMLElement|null>(null);
  const onCloseRef=useRef(onClose);
  onCloseRef.current=onClose;

  useEffect(()=>{
    const previous=document.body.style.overflow;
    document.body.style.overflow='hidden';
    return()=>{document.body.style.overflow=previous};
  },[]);

  const load=useCallback(async()=>{
    setLoading(true);
    setError('');
    setNotice('');
    const[systemResult,settingsResult]=await Promise.allSettled([
      api.system(),
      api.getSettings(),
    ]);
    setSystem(systemResult.status==='fulfilled'?systemResult.value:null);
    setStatusUnavailable(systemResult.status==='rejected');
    if(settingsResult.status==='fulfilled'){
      setSettings(settingsResult.value);
      const next=toDraft(settingsResult.value);
      setDraft(next);
      setOriginal(next);
      if(systemResult.status==='rejected')setNotice('Access status unavailable. Settings are read-only.');
    }else{
      setError(settingsResult.reason instanceof Error?settingsResult.reason.message:'Unable to load system settings.');
    }
    setLoading(false);
  },[]);

  useEffect(()=>{void load()},[load]);
  // Access and operation mode can change in the dashboard or another station
  // session while this dialog stays open. Refresh those without losing edits.
  useEffect(()=>{
    let active=true;
    let pending=false;
    const refresh=async()=>{
      if(pending)return;
      pending=true;
      try{
        const next=await api.system();
        if(active){
          setSystem(next);
          setStatusUnavailable(false);
        }
      }catch{
        if(active)setStatusUnavailable(true);
      }finally{pending=false}
    };
    const onRefresh=()=>{void refresh()};
    const timer=window.setInterval(onRefresh,3000);
    window.addEventListener('lens-system-changed',onRefresh);
    window.addEventListener('focus',onRefresh);
    return()=>{
      active=false;
      window.clearInterval(timer);
      window.removeEventListener('lens-system-changed',onRefresh);
      window.removeEventListener('focus',onRefresh);
    };
  },[]);
  useEffect(()=>{
    if(!openerRef.current&&document.activeElement instanceof HTMLElement&&!dialogRef.current?.contains(document.activeElement))openerRef.current=document.activeElement;
    closeRef.current?.focus({preventScroll:true});
    const focusable=()=>Array.from(dialogRef.current?.querySelectorAll<HTMLElement>(
      'a[href],button:not([disabled]),input:not([disabled]):not([type="hidden"]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'
    )||[]).filter(element=>element.getClientRects().length>0&&!element.closest('[inert]'));
    const onKey=(event:KeyboardEvent)=>{
      if(event.target instanceof Element&&event.target.closest('.filterPickerDialog,.cameraWorkbench'))return;
      if(event.key==='Escape'){
        event.preventDefault();
        event.stopPropagation();
        onCloseRef.current();
        return;
      }
      if(event.key!=='Tab')return;
      const items=focusable();
      const first=items[0]||dialogRef.current;
      const last=items[items.length-1]||dialogRef.current;
      if(!first||!last)return;
      const active=document.activeElement;
      if(event.shiftKey&&(!dialogRef.current?.contains(active)||active===first)){
        event.preventDefault();
        last.focus({preventScroll:true});
      }else if(!event.shiftKey&&(!dialogRef.current?.contains(active)||active===last)){
        event.preventDefault();
        first.focus({preventScroll:true});
      }
    };
    const onFocusIn=(event:FocusEvent)=>{
      if(event.target instanceof Element&&event.target.closest('.filterPickerDialog,.cameraWorkbench'))return;
      if(event.target instanceof Node&&!dialogRef.current?.contains(event.target))closeRef.current?.focus({preventScroll:true});
    };
    document.addEventListener('keydown',onKey,true);
    document.addEventListener('focusin',onFocusIn);
    return()=>{
      document.removeEventListener('keydown',onKey,true);
      document.removeEventListener('focusin',onFocusIn);
      const opener=openerRef.current;
      if(opener?.isConnected)queueMicrotask(()=>{if(opener.isConnected)opener.focus({preventScroll:true})});
    };
  },[]);

  const role=system?.session.role;
  const setup=system?.mode==='SETUP';
  // Machine settings follow the manual's Service/Admin permission. UI appearance
  // customization remains governed independently by UIProvider's Superuser gate.
  const authorized=!!system?.session.logged_in&&hasServiceAccess(role);
  const canStartAutomatic=!!system?.session.logged_in&&role!=='NoUser'&&setup;
  const editable=authorized&&setup&&!statusUnavailable;
  const dirty=!!draft&&!!original&&JSON.stringify(draft)!==JSON.stringify(original);

  function closeModelConfiguration(){
    setConfigurationModel(null);
    requestAnimationFrame(()=>{
      const selector=configurationModel==='classification'
        ? '[aria-label="Configure Classification"]'
        : '[aria-label="Configure ML Detection"]';
      dialogRef.current?.querySelector<HTMLButtonElement>(selector)?.focus({preventScroll:true});
    });
  }

  function patch<K extends keyof SettingsDraft>(key:K,value:SettingsDraft[K]){
    setDraft(current=>current?{...current,[key]:value}:current);
    setError('');
    setNotice('');
  }

  async function browseOutput(path?:string){
    setFolderPicker(true);
    setFolderBusy(true);
    setFolderError('');
    try{setFolders(await api.localFolders(path))}
    catch(cause){setFolderError((cause as Error).message)}
    finally{setFolderBusy(false)}
  }

  async function enableEditing(){
    if(!authorized||statusUnavailable||saving)return;
    setSaving(true);
    setError('');
    setNotice('');
    try{
      const latest=await api.system();
      setSystem(latest);
      if(!latest.session.logged_in||!hasServiceAccess(latest.session.role)){
        throw new Error('Sign in as Service or Administrator to edit settings.');
      }
      if(latest.mode!=='SETUP')await api.setMode('SETUP');
      const updated=await api.system();
      setSystem(updated);
      if(updated.mode!=='SETUP')throw new Error('Unable to enter Setup mode. Try again.');
      setNotice('Setup mode enabled. Choose the inspection model, then press Apply.');
    }catch(cause){
      setError(cause instanceof Error?cause.message:'Unable to enable editing.');
    }finally{setSaving(false)}
  }

  async function startAutomatic(){
    if(!canStartAutomatic||statusUnavailable||saving||loading||configOpen)return;
    const blocker=hardwareAutomaticBlock||(dirty?'Apply your settings before starting Automatic.':'');
    if(blocker){
      setError(blocker);
      setNotice('');
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    try{
      await hardwareApi.startAutomatic();
      onClose();
      router.push('/dashboard');
    }catch(cause){
      setError(cause instanceof Error?cause.message:'Unable to start Automatic.');
    }finally{setSaving(false)}
  }

  async function switchToAutomatic(){
    if(!canStartAutomatic||statusUnavailable||saving||loading||configOpen)return;
    if(dirty){setError('Apply your changes before switching to Automatic, or close and reopen Settings to discard them.');return}
    if(hardwareAutomaticBlock){setError(hardwareAutomaticBlock);return}
    setSaving(true);setError('');setNotice('');
    try{
      await api.setMode('AUTO');
      setSystem(await api.system());
      setNotice('Automatic mode enabled. Open Inspection to run the uploaded dataset, or start camera inspection from Dashboard.');
    }catch(cause){setError(cause instanceof Error?cause.message:'Unable to switch to Automatic mode.');}
    finally{setSaving(false)}
  }

  async function apply(event:React.FormEvent<HTMLFormElement>){
    event.preventDefault();
    if(!draft||!original||!settings||!editable||!dirty||saving||configOpen)return;
    const problem=validate(draft,original);
    if(problem){setError(problem);return}
    setSaving(true);
    setError('');
    setNotice('');
    try{
      // The endpoint replaces the entire object. Preserve fresh backend fields,
      // including settings another tab may have changed since this dialog opened.
      const[latestSystem,latestSettings]=await Promise.all([
        api.system(),
        api.getSettings(),
      ]);
      setSystem(latestSystem);
      if(latestSystem.mode!=='SETUP'||!latestSystem.session.logged_in||!hasServiceAccess(latestSystem.session.role)){
        setError('Switch to Setup mode and sign in as Service or Administrator to apply machine settings.');
        return;
      }
      const same=(a:unknown,b:unknown)=>JSON.stringify(a)===JSON.stringify(b);
      const changedKeys=(Object.keys(draft) as (keyof SettingsDraft)[]).filter(key=>!same(draft[key],original[key]));
      const latestDraft=toDraft(latestSettings);
      const conflictingKey=changedKeys.find(key=>!same(latestDraft[key],original[key])&&!same(latestDraft[key],draft[key]));
      if(conflictingKey){
        setError('This setting changed in another session. Reopen Settings to review the latest value.');
        return;
      }
      const payload:SystemSettingsPayload={
        ...latestSettings,
        ...(changedKeys.includes('inspection_pipeline')||changedKeys.includes('pipeline_execution')?{
          inspection_pipeline:changedKeys.includes('inspection_pipeline')?draft.inspection_pipeline:latestDraft.inspection_pipeline,
          pipeline_execution:changedKeys.includes('pipeline_execution')?draft.pipeline_execution:latestDraft.pipeline_execution,
        }:{}),
        ...(changedKeys.includes('defect_overlay_overlap')?{defect_overlay_overlap:draft.defect_overlay_overlap}:{}),
        ...(changedKeys.includes('inspection_model_type')?{inspection_model_type:draft.inspection_model_type}:{}),
        ...(changedKeys.includes('detection_profile')?{detection_profile:draft.detection_profile}:{}),
        ...(changedKeys.includes('ml_model_type')?{ml_model_type:draft.ml_model_type}:{}),
        ...(changedKeys.includes('plc_ams_net_id')?{plc_ams_net_id:draft.plc_ams_net_id.trim()}:{}),
        ...(changedKeys.includes('plc_port')?{plc_port:Number(draft.plc_port)}:{}),
        ...(changedKeys.includes('triggerbox_ip')?{triggerbox_ip:draft.triggerbox_ip.trim()}:{}),
        ...(changedKeys.includes('autologoff_minutes')?{autologoff_minutes:Number(draft.autologoff_minutes)}:{}),
        ...(changedKeys.includes('output_directory')?{output_directory:draft.output_directory.trim()}:{}),
        ...(changedKeys.includes('csv_memory_interval_minutes')?{csv_memory_interval_minutes:Number(draft.csv_memory_interval_minutes)}:{}),
        ...(changedKeys.includes('csv_memory_enabled')?{csv_memory_enabled:draft.csv_memory_enabled}:{}),
        ...(changedKeys.includes('csv_retention_minutes')?{csv_retention_minutes:Number(draft.csv_retention_minutes)}:{}),
        ...(changedKeys.includes('image_format')?{image_format:draft.image_format}:{}),
        ...(changedKeys.includes('camera_trigger_pulse_distance_ms')?{camera_trigger_pulse_distance_ms:Number(draft.camera_trigger_pulse_distance_ms)}:{}),
        ...(changedKeys.includes('image_processing_timeout_ms')?{image_processing_timeout_ms:Number(draft.image_processing_timeout_ms)}:{}),
      };
      const saved=await api.saveSettings(payload);
      setSettings(saved);
      const next=toDraft(saved);
      setDraft(next);
      setOriginal(next);
      setNotice('Settings applied and saved to Outbox.');
      window.dispatchEvent(new Event('lens-system-settings-changed'));
    }catch(cause){
      setError(cause instanceof Error?cause.message:'Unable to apply system settings.');
    }finally{setSaving(false)}
  }

  const readOnlyMessage=statusUnavailable||!system?'Connection status unavailable. Changes are disabled.':!authorized?'Sign in as Service or Administrator to edit settings.':!setup?'Switch to Setup to enable editing.':'';
  const localTab=tab==='hardware'||tab==='tools';
  const footerMessage=error||readOnlyMessage||notice||(dirty?'Unsaved changes':'');


  return <div className="settingsModal" role="presentation" onPointerDown={event=>{if(event.target===event.currentTarget)onClose()}}>
    <section ref={dialogRef} className="settingsWindow settingsManualWindow" role="dialog" aria-modal="true" aria-labelledby="settings-title" aria-describedby="settings-subtitle" tabIndex={-1}>
      <header className="settingsHeader">
        <span className="settingsHeaderIcon"><Settings2 aria-hidden="true"/></span>
        <div className="settingsHeaderCopy"><h2 id="settings-title">Settings</h2><span>Inspection workstation</span></div>
        <span className={`settingsMode ${setup?'is-setup':'is-auto'}`}><i/>{system?.mode==='SETUP'?'Setup':system?.mode==='AUTO'?'Automatic':'Offline'}</span>
        <button ref={closeRef} type="button" className="settingsClose" onClick={onClose} aria-label="Close settings"><X/></button>
      </header>

      <div className="settingsContext" id="settings-subtitle">
        <dl className="settingsStationIdentity">
          <div><dt>Line</dt><dd title={system?.settings.line_name}>{system?.settings.line_name||'—'}</dd></div>
          <div><dt>Station</dt><dd title={system?.settings.station_name}>{system?.settings.station_name||'—'}</dd></div>
          <div><dt>Access</dt><dd title={role}>{role||'Unavailable'}</dd></div>
        </dl>
        {(authorized&&!setup||canStartAutomatic)&&<div className="settingsModeActions">
          {authorized&&!setup&&<button type="button" className="settingsEnableEditing" onClick={()=>void enableEditing()} disabled={statusUnavailable||saving||loading}>{saving?<Loader2 className="settingsSpinner"/>:<Settings2/>}Switch to Setup</button>}
          {canStartAutomatic&&<button type="button" className="settingsEnableEditing" onClick={()=>void switchToAutomatic()} disabled={statusUnavailable||saving||loading||configOpen} title="Apply changes first. Changes mode without connecting or triggering cameras.">{saving?<Loader2 className="settingsSpinner"/>:<Play/>}Switch to Automatic</button>}
          {canStartAutomatic&&<button type="button" className="settingsEnableEditing" onClick={()=>void startAutomatic()} disabled={statusUnavailable||saving||loading||configOpen} title="Starts the connected four-camera acquisition loop">Start cameras</button>}
        </div>}
      </div>

      {loading?<div className="settingsLoading"><Loader2 className="settingsSpinner"/><span>Loading system settings…</span></div>:!draft?<div className="settingsLoading settingsLoadError"><span>{error||'System settings are unavailable.'}</span><button type="button" onClick={()=>void load()}>Retry</button></div>:<form className={configOpen?"settingsForm settingsEditingModel":"settingsForm"} onSubmit={event=>void apply(event)}>
        <nav className="settingsManualTabs" aria-label="Machine settings sections">
          <button type="button" disabled={configOpen} aria-pressed={tab==='general'} className={tab==='general'?'active':''} onClick={()=>setTab('general')}><Settings2/>General &amp; storage</button>
          <button type="button" disabled={configOpen} aria-pressed={tab==='timing'} className={tab==='timing'?'active':''} onClick={()=>setTab('timing')}><Clock3/>Trigger timing</button>
          <button type="button" aria-pressed={tab==='inspection'} className={tab==='inspection'?'active':''} onClick={()=>setTab('inspection')}><BrainCircuit/>Inspection model</button>
          <button type="button" disabled={configOpen||!authorized} title={authorized?'Local hardware commissioning':'Service or Administrator access required'} aria-pressed={tab==='hardware'} className={tab==='hardware'?'active':''} onClick={()=>setTab('hardware')}><Cable/>Hardware</button>
          <button type="button" disabled={configOpen||!system?.session.logged_in} aria-pressed={tab==='tools'} className={tab==='tools'?'active':''} onClick={()=>setTab('tools')}><Activity/>Workstation</button>
          <span>{system?.settings.wt_capacity||16} positions / tray</span>
        </nav>
        <div className="settingsTabStage">
          {tab==='general'&&<div className="settingsFields">
            <div className="settingsGeneralColumn">
              <section className="settingsSection" aria-labelledby="settings-connection-title">
                <div className="settingsSectionHeading"><span><Network/></span><h3 id="settings-connection-title">Controller connection</h3></div>
                <div className="settingsCsvFields settingsPlcFields">
                  <label>AMS-Net ID<input value={draft.plc_ams_net_id} onChange={event=>patch('plc_ams_net_id',event.target.value)} disabled={!editable||saving} autoComplete="off" spellCheck={false} placeholder="5.1.204.160.1.1"/></label>
                  <label>Port<input type="number" min="1" max="65535" step="1" value={draft.plc_port} onChange={event=>patch('plc_port',event.target.value)} disabled={!editable||saving} placeholder="801"/></label>
                </div>
                <label>Trigger box IP address<input value={draft.triggerbox_ip} onChange={event=>patch('triggerbox_ip',event.target.value)} disabled={!editable||saving} autoComplete="off" spellCheck={false} inputMode="decimal" placeholder="192.168.10.40"/></label>
              </section>
              <section className="settingsSection settingsSession" aria-labelledby="settings-session-title">
                <div className="settingsSectionHeading"><span><Clock3/></span><h3 id="settings-session-title">Session</h3></div>
                <label>Auto-logoff (min)<input type="number" min="1" max="120" step="1" value={draft.autologoff_minutes} onChange={event=>patch('autologoff_minutes',event.target.value)} disabled={!editable||saving}/></label>
              </section>
            </div>
            <div className="settingsGeneralColumn">
              <section className="settingsSection settingsSpc" aria-labelledby="settings-spc-title">
                <div className="settingsSectionHeading"><span><HardDrive/></span><h3 id="settings-spc-title">Storage &amp; images</h3></div>
                <div className="settingsOutputFolder">
                  <label>Output folder<input value={draft.output_directory} onChange={event=>patch('output_directory',event.target.value)} disabled={!editable||saving} autoComplete="off" spellCheck={false} placeholder="Absolute path on the inspection PC"/></label>
                  <button type="button" aria-label="Browse for the storage location" disabled={!editable||saving} onClick={()=>void browseOutput(draft.output_directory||undefined)}><FolderOpen/></button>
                </div>
                <fieldset className="settingsImageFormat" disabled={!editable||saving}>
                  <legend>Image output format <small>All illuminations</small></legend>
                  <label className={draft.image_format==='BMP'?'selected':''}><input type="radio" name="settings-image-format" value="BMP" checked={draft.image_format==='BMP'} onChange={()=>patch('image_format','BMP')}/><b>BMP</b><span>Bitmap</span></label>
                  <label className={draft.image_format==='TIF'?'selected':''}><input type="radio" name="settings-image-format" value="TIF" checked={draft.image_format==='TIF'} onChange={()=>patch('image_format','TIF')}/><b>TIFF</b><span>Metadata supported</span></label>
                </fieldset>
              </section>
              <section className="settingsSection settingsCsv" aria-labelledby="settings-csv-title">
                <div className="settingsSectionHeading"><span><Database/></span><h3 id="settings-csv-title">CSV statistics</h3>
                  <label className="settingsSwitch"><input type="checkbox" checked={draft.csv_memory_enabled} onChange={event=>patch('csv_memory_enabled',event.target.checked)} disabled={!editable||saving}/><span aria-hidden="true"/><b>{draft.csv_memory_enabled?'Enabled':'Disabled'}</b></label>
                </div>
                <div className="settingsCsvFields">
                  <label>Save interval (min)<input type="number" min="1" max="1440" step="1" value={draft.csv_memory_interval_minutes} onChange={event=>patch('csv_memory_interval_minutes',event.target.value)} disabled={!editable||saving}/></label>
                  <label>Delete after (min)<input type="number" min="0" step="1" value={draft.csv_retention_minutes} onChange={event=>patch('csv_retention_minutes',event.target.value)} disabled={!editable||saving}/></label>
                </div>
              </section>
            </div>
            <section className="settingsSection settingsOutputFolders" aria-labelledby="settings-output-folders">
              <div className="settingsSectionHeading"><span><FolderOpen/></span><h3 id="settings-output-folders">Output subfolders</h3></div>
              <dl className="settingsDetailGrid settingsDestinationGrid">
                {outputLocations.map(([name,detail])=><div key={name}><dt>{name}</dt><dd>{detail}</dd></div>)}
              </dl>
            </section>
          </div>}
          {tab==='timing'&&<TimingPanel draft={draft} capacity={system?.settings.wt_capacity||16} disabled={!editable||saving} patch={patch}/>}
          {tab==='hardware'&&<HardwarePanel editable={editable&&!saving} onAutomaticBlockChange={setHardwareAutomaticBlock}/>}
          {tab==='tools'&&settings&&(system?.session.logged_in?<WorkstationTools key={system.session.username} settings={settings} role={role} editable={editable&&!saving} dirty={dirty} onActivated={saved=>{setSettings(saved);const next=toDraft(saved);setDraft(next);setOriginal(next);window.dispatchEvent(new Event('lens-system-settings-changed'))}}/>:<div className="settingsLoading">Sign in to use workstation tools.</div>)}
          {tab==='inspection'&&configurationModel&&<MLConfigurationEditor modelType={configurationModel} editable={editable&&!saving} onClose={closeModelConfiguration}/>}
          {tab==='inspection'&&!configOpen&&<div className="settingsInspectionFields">
            <div className="settingsInspectionHeading">
              <div><h3>Inspection pipeline</h3><p>Applies to folders, individual lenses, and camera frames.</p></div>
              <span className="settingsModelCount">{draft.inspection_pipeline.length} of {inspectionModels.length} models enabled</span>
            </div>
            <div className="settingsModelOptions" role="group" aria-label="Inspection models">
              {inspectionModels.map(({value,label,detail,Icon})=>{
                const enabled=draft.inspection_pipeline.includes(value);
                const configuration=value==='detection'
                  ? draft.detection_profile==='tiled'?'detection-tiled':'detection'
                  : 'classification';
                return <section key={value} className={`settingsModelOption ${enabled?'selected':''}`}>
                  <label className="settingsModelToggle">
                    <span className="settingsModelIcon"><Icon aria-hidden="true"/></span>
                    <span><b>{label}</b><small>{detail}</small></span>
                    <input type="checkbox" aria-label={value==='detection'?'Enable ML detection':`Enable ${label}`} checked={enabled}
                      disabled={!editable||saving||(enabled&&draft.inspection_pipeline.length===1)}
                      onChange={()=>patch('inspection_pipeline',enabled?draft.inspection_pipeline.filter(stage=>stage!==value):[...draft.inspection_pipeline,value])}/>
                  </label>
                  {value==='detection'&&<fieldset className="settingsDetectionMethods" disabled={!enabled||!editable||saving}>
                    <legend>Detection method</legend>
                    <div>
                      {detectionMethods.map(method=><label key={method.value}>
                        <input type="radio" name="settings-detection-method" value={method.value}
                          checked={draft.detection_profile===method.value}
                          onChange={()=>patch('detection_profile',method.value)}/>
                        <span><b>{method.label}</b><small>{method.detail}</small></span>
                      </label>)}
                    </div>
                  </fieldset>}
                  {value==='rule-based'&&<dl className="settingsDetailGrid settingsModelDetails">
                    <div><dt>Input</dt><dd>Four illuminations</dd></div>
                    <div><dt>Output</dt><dd>Defect regions and measurements</dd></div>
                  </dl>}
                  {value==='classification'&&<dl className="settingsDetailGrid settingsModelDetails">
                    <div><dt>Output</dt><dd>Lens class and confidence</dd></div>
                    <div><dt>Localization</dt><dd>No bounding boxes</dd></div>
                  </dl>}
                  {value!=='rule-based'&&<button type="button" className="settingsModelConfigure"
                    aria-label={`Configure ${label}`} onClick={()=>setConfigurationModel(configuration)}
                    disabled={!authorized||saving}><Settings2 aria-hidden="true"/>Configure</button>}
                </section>;
              })}
            </div>
            <div className="settingsInspectionPolicies">
              <section className="settingsSection settingsPipeline" aria-label="Inspection execution">
                <div className="settingsPipelineHeader">
                  <h4>Model order</h4>
                  <label className="settingsPipelineHeading">Execution
                    <select aria-label="Pipeline execution" value={draft.pipeline_execution} disabled={!editable||saving} onChange={event=>patch('pipeline_execution',event.target.value as PipelineExecution)}>
                      <option value="parallel">Run in parallel</option>
                      <option value="all">Run in listed order</option>
                      <option value="filter">Stop on NOK</option>
                    </select>
                  </label>
                </div>
                <ol>{draft.inspection_pipeline.map((stage,index)=><li key={stage}><span className="settingsPipelineRank">{index+1}</span><strong>{stage==='detection'?(draft.detection_profile==='tiled'?'ML Detection · Tiled':'ML Detection · Full image'):stage==='classification'?'Classification':'Rule-based · HALCON'}</strong><button type="button" aria-label={`Move ${stage} earlier`} disabled={!editable||saving||index===0} onClick={()=>{const order=[...draft.inspection_pipeline];[order[index-1],order[index]]=[order[index],order[index-1]];patch('inspection_pipeline',order)}}>↑</button><button type="button" aria-label={`Move ${stage} later`} disabled={!editable||saving||index===draft.inspection_pipeline.length-1} onClick={()=>{const order=[...draft.inspection_pipeline];[order[index],order[index+1]]=[order[index+1],order[index]];patch('inspection_pipeline',order)}}>↓</button></li>)}</ol>
                <dl className="settingsDetailGrid">
                  <div><dt>Run behavior</dt><dd>{draft.pipeline_execution==='parallel'?'Selected models run concurrently.':draft.pipeline_execution==='filter'?'The first NOK skips the remaining models.':'Each selected model runs in order.'}</dd></div>
                  <div><dt>Lens decision</dt><dd>Any NOK rejects the lens. Model errors fail inspection.</dd></div>
                </dl>
              </section>
              <section className="settingsSection settingsInspectionControls" aria-label="Defect overlays">
                <h4>Defect overlays</h4>
                <div className="settingsOverlapControl">
                  <label htmlFor="settings-defect-overlap">Overlapping ML and HALCON boxes</label>
                  <select id="settings-defect-overlap" aria-describedby="settings-defect-overlap-hint" value={draft.defect_overlay_overlap} disabled={!editable||saving} onChange={event=>patch('defect_overlay_overlap',event.target.value as DefectOverlayOverlap)}>
                    <option value="show-both">Show both findings</option>
                    <option value="prefer-last">Show lower-listed model only</option>
                  </select>
                  <small id="settings-defect-overlap-hint">Controls the displayed boxes. The inspection decision stays the same.</small>
                </div>
                {draft.inspection_pipeline.includes('detection')&&draft.inspection_pipeline.includes('rule-based')?
                  <div className="settingsOverlayPreview">
                    <div className="settingsOverlayExample" aria-hidden="true">
                      <i className="settingsOverlayDetection" hidden={draft.defect_overlay_overlap==='prefer-last'&&draft.inspection_pipeline.indexOf('detection')<draft.inspection_pipeline.indexOf('rule-based')}/>
                      <i className="settingsOverlayHalcon" hidden={draft.defect_overlay_overlap==='prefer-last'&&draft.inspection_pipeline.indexOf('rule-based')<draft.inspection_pipeline.indexOf('detection')}/>
                    </div>
                    <div><b>Display preview</b><p>{draft.defect_overlay_overlap==='show-both'
                      ?'Both overlapping boxes stay visible.'
                      :draft.inspection_pipeline.indexOf('detection')>draft.inspection_pipeline.indexOf('rule-based')
                        ?'The ML Detection box takes priority.'
                        :'The HALCON box takes priority.'}</p></div>
                  </div>:<p className="settingsFieldNote">The overlap rule applies when both ML Detection and HALCON are enabled.</p>}
              </section>
            </div>
          </div>}
        </div>

        {!configOpen&&<footer className="settingsFooter">
          <p className={error?'is-error':notice&&!readOnlyMessage?'is-success':''} role="status" aria-live="polite" title={footerMessage}>{footerMessage}</p>
          <button type="button" className="settingsCancel" onClick={onClose}>{localTab?'Close':'Cancel'}</button>
          {!localTab&&<button type="submit" className="settingsApply" disabled={!editable||!dirty||saving}>{saving?<Loader2 className="settingsSpinner"/>:<Save/>}Apply</button>}
        </footer>}
      </form>}
    </section>
    {folderPicker&&<BackendFolderPicker title="Choose a storage location" folders={folders} busy={folderBusy} error={folderError}
      onNavigate={path=>void browseOutput(path)} onSelect={path=>{patch('output_directory',path);setFolderPicker(false)}} onClose={()=>setFolderPicker(false)}/>}
  </div>;
}

function TimingPanel({draft,capacity,disabled,patch}:{draft:SettingsDraft;capacity:number;disabled:boolean;patch:<K extends keyof SettingsDraft>(key:K,value:SettingsDraft[K])=>void}){
  const spacing=Number(draft.camera_trigger_pulse_distance_ms),processing=Number(draft.image_processing_timeout_ms);
  const valid=validWholeNumber(draft.camera_trigger_pulse_distance_ms,1)&&validWholeNumber(draft.image_processing_timeout_ms,1);
  const triggerSpan=valid?(capacity-1)*spacing:0;
  const total=valid?triggerSpan+processing:0;
  const positions=Array.from({length:capacity},(_,index)=>index+1);
  return <div className="settingsTimingFields" data-roomy-preview={capacity>=12&&capacity<=32||undefined}>
    <div className="settingsTimingSidebar">
      <section className="settingsSection settingsTimingInputs" aria-labelledby="settings-timing-title">
        <div className="settingsSectionHeading"><span><Clock3/></span><h3 id="settings-timing-title">Trigger parameters</h3></div>
        <label>Camera trigger spacing<input type="number" min="1" step="1" value={draft.camera_trigger_pulse_distance_ms} onChange={event=>patch('camera_trigger_pulse_distance_ms',event.target.value)} disabled={disabled}/><small>Milliseconds between lens triggers</small></label>
        <label>Image processing timeout<input type="number" min="1" step="1" value={draft.image_processing_timeout_ms} onChange={event=>patch('image_processing_timeout_ms',event.target.value)} disabled={disabled}/><small>Milliseconds after the final lens trigger</small></label>
      </section>
      <section className="settingsSection settingsTriggerWindow" aria-labelledby="settings-trigger-window-title">
        <div className="settingsSectionHeading"><span><Clock3/></span><h3 id="settings-trigger-window-title">Tray schedule</h3></div>
        <dl className="settingsDetailGrid settingsTimingTotals">
          <div><dt>Final trigger</dt><dd>{valid?`${triggerSpan.toLocaleString()} ms`:'—'}</dd></div>
          <div><dt>Tray deadline</dt><dd>{valid?`${total.toLocaleString()} ms`:'—'}</dd></div>
        </dl>
        <div className="settingsTriggerWindowTrack" aria-hidden="true">
          {valid&&<><i style={{width:`${triggerSpan/total*100}%`}}/><i/></>}
        </div>
        <p className="settingsTimingNotice">{valid?'Schedule starts at the first trigger (0 ms).':'Enter positive whole numbers to preview the schedule.'} Timing is a preview until a controller is connected.</p>
      </section>
    </div>
    <section className="settingsSection settingsTimingPreview" aria-labelledby="settings-timeout-title">
      <div className="settingsSectionHeading"><span><Network/></span><h3 id="settings-timeout-title">Time available by position</h3></div>
      <div className="settingsTimingLegend"><span><i/>Remaining triggers</span><span><i/>Processing timeout</span><em>ms</em></div>
      <div className={`settingsTimeoutRows ${capacity>32?'many-positions':''}`} role="list" aria-label="Per-position timeout preview">
        {positions.map(position=>{
          const offset=(position-1)*spacing,remaining=(capacity-position)*spacing+processing;
          return <div key={position} className="settingsTimeoutRow" role="listitem" aria-label={`Position ${position}: ${valid?`${remaining} milliseconds available, trigger at ${offset} milliseconds`:'enter valid timing values'}`}>
            <span>P{position}</span><i className="settingsTimeoutTrack" aria-hidden="true">{valid&&<><em style={{left:`${offset/total*100}%`,width:`${(capacity-position)*spacing/total*100}%`}}/><b style={{left:`${(capacity-1)*spacing/total*100}%`,width:`${processing/total*100}%`}}/></>}</i><strong>{valid?remaining.toLocaleString():'—'}</strong>
          </div>;
        })}
      </div>
      <p className="settingsTimingFormula">(Tray capacity − position) × trigger spacing + processing timeout</p>
    </section>
  </div>;
}

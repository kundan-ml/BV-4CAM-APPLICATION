'use client';

import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,Loader2,RefreshCw,Save,ShieldCheck,X} from 'lucide-react';
import {api} from '@/lib/api';
import {SettingsPagination,useShortSettingsViewport} from './SettingsPagination';
import type {ClassificationConfig,CommonModelConfig,DetectionConfig,Illumination,MLConfigurationType,ModelConfiguration} from '@/lib/ml-model-settings';
import '@/app/settings-model-editor.css';

const channels:{key:Illumination;label:string}[]=[
  {key:'h',label:'Telecentric'},{key:'d',label:'Dark Field'},
  {key:'n',label:'Diffuse Bright Field'},{key:'p',label:'Phase Contrast'},
];

export function MLConfigurationEditor({modelType,editable,onClose}:{modelType:MLConfigurationType;editable:boolean;onClose:()=>void}){
  const[value,setValue]=useState<ModelConfiguration|null>(null);
  const[original,setOriginal]=useState('');
  const[loading,setLoading]=useState(true);
  const[saving,setSaving]=useState(false);
  const[error,setError]=useState('');
  const[notice,setNotice]=useState('');
  const[reload,setReload]=useState(0);
  const[tab,setTab]=useState<'parameters'|'classes'>('parameters');
  const[editingClassMap,setEditingClassMap]=useState(false);
  const[classOffset,setClassOffset]=useState(0);
  const[thresholdChannel,setThresholdChannel]=useState<'fallback'|'h'|'p'>('h');
  const classPageSize = useShortSettingsViewport() ? 2 : 5;
  const backButtonRef=useRef<HTMLButtonElement>(null);
  useEffect(()=>{backButtonRef.current?.focus({preventScroll:true})},[]);
  useEffect(()=>{
    let active=true;setLoading(true);setError('');setNotice('');
    api.modelConfiguration(modelType).then(next=>{
      if(active){setValue(next);setOriginal(JSON.stringify(next))}
    }).catch(cause=>{if(active)setError(cause instanceof Error?cause.message:'Unable to load model configuration.')})
      .finally(()=>{if(active)setLoading(false)});
    return()=>{active=false};
  },[modelType,reload]);
  const dirty=!!value&&JSON.stringify(value)!==original;
  function common(patch:Partial<Omit<CommonModelConfig,'device'>>){
    setValue(current=>current?{...current,config:{...current.config,...patch}} as ModelConfiguration:null);
    setError('');setNotice('');
  }
  function detection(patch:Partial<DetectionConfig>){
    setValue(current=>current&&current.model_type!=='classification'?{...current,config:{...current.config,...patch}}:current);
    setError('');setNotice('');
  }
  function classification(patch:Partial<ClassificationConfig>){
    setValue(current=>current?.model_type==='classification'?{...current,config:{...current.config,...patch}}:current);
    setError('');setNotice('');
  }
  async function save(){
    if(!value||!editable||saving||!dirty)return;
    if(!value.config.channels.length){setError('Select at least one illumination.');return}
    if(!value.config.model_path.trim()){setError('Enter a model path on the backend computer.');return}
    setSaving(true);setError('');setNotice('');
    try{
      const next=await api.saveModelConfiguration(value);
      setValue(next);setOriginal(JSON.stringify(next));
      setNotice('Model configuration saved. It applies to the next inspection.');
      window.dispatchEvent(new Event('lens-status-legend-changed'));
    }catch(cause){setError(cause instanceof Error?cause.message:'Unable to save model configuration.')}
    finally{setSaving(false)}
  }
  function close(){
    if(!dirty||window.confirm('Discard unsaved model configuration changes?'))onClose();
  }
  const config=value?.config;
  const illuminationThresholds=value&&value.model_type!=='classification'?value.config.illumination_thresholds:undefined;
  const selectedThresholds=thresholdChannel==='fallback'?undefined:illuminationThresholds?.[thresholdChannel];
  function updateThreshold(code:string, threshold:number){
    if(!value||value.model_type==='classification')return;
    if(thresholdChannel==='fallback'||!selectedThresholds){
      detection({thresholds:{...value.config.thresholds,[code]:threshold}});
      return;
    }
    detection({illumination_thresholds:{
      ...illuminationThresholds,[thresholdChannel]:{...selectedThresholds,[code]:threshold}
    }});
  }
  const disabled=!editable||saving;
  const classCount = value?.model_type==='classification' ? value.config.classes.length : value?.config.class_order.length ?? 0;
  const page = Math.min(Math.floor(classOffset / classPageSize), Math.max(0, Math.ceil(classCount / classPageSize) - 1));
  const start = page * classPageSize;
  const end = start + classPageSize;
  return <div className="mlConfigurationEditor" aria-label="ML model configuration">
    <header className="mlEditorHeading">
      <button ref={backButtonRef} type="button" onClick={close} disabled={saving}><ArrowLeft/>Models</button>
      <div><h3>{modelType==='classification'?'TensorFlow classification':modelType==='detection-tiled'?'YOLO detection · Tiled':'YOLO detection · Standard'}</h3></div>
      <button type="button" onClick={()=>{if(!dirty||window.confirm('Discard changes and reload?'))setReload(v=>v+1)}} disabled={loading||saving} title="Reload saved configuration"><RefreshCw/>Reload</button>
      <nav className="mlEditorTabs" aria-label="Model configuration sections">
        <button type="button" aria-pressed={tab==='parameters'} onClick={()=>setTab('parameters')}>Setup</button>
        <button type="button" aria-pressed={tab==='classes'} onClick={()=>setTab('classes')}>Class thresholds</button>
      </nav>
    </header>
    {loading?<div className="mlEditorEmpty"><Loader2 className="settingsSpinner"/>Loading model configuration…</div>:!value||!config?<div className="mlEditorEmpty" role="alert">{error}</div>:<div key={tab} className="mlEditorBody">
      {tab==='parameters'?<div className="mlEditorParameters">
        <fieldset className="mlBasicFields" disabled={disabled}>
          <legend>Model setup</legend>
          <div className="mlModelSelection mlWide">
            <label>Model file<input value={config.model_path} onChange={e=>common({model_path:e.target.value})} autoComplete="off" spellCheck={false}/><small>Relative paths use the application data folder.</small></label>
            <label>Device<select value={config.device} onChange={e=>value.model_type==='classification'?classification({device:e.target.value as ClassificationConfig['device']}):detection({device:e.target.value})}>
              <option value="auto">Auto</option><option value="cpu">CPU</option><option value="0">GPU 0</option>
              {!['auto','cpu','0'].includes(config.device)&&<option value={config.device}>{config.device}</option>}
            </select></label>
          </div>
          <div className="mlWide mlChannelOptions" role="group" aria-label="Illuminations">
            <span>Illuminations</span>
            {channels.map(channel=>{
              const required=value.model_type!=='classification'&&value.config.paired_illuminations&&(channel.key==='h'||channel.key==='p');
              return <label key={channel.key} title={required?'Required for paired detection':undefined}>
                <input type="checkbox" disabled={required} checked={config.channels.includes(channel.key)}
                  onChange={e=>common({channels:e.target.checked?[...config.channels,channel.key]:config.channels.filter(c=>c!==channel.key)})}/>
                {channel.label}
              </label>;
            })}
            {value.model_type!=='classification'&&value.config.paired_illuminations&&<small>Paired detection requires Telecentric and Phase Contrast.</small>}
          </div>
        </fieldset>
        <details className="mlAdvanced">
          <summary>Advanced settings</summary>
          <div className="mlAdvancedFields">
            <fieldset disabled={disabled}>
              <legend>Runtime</legend>
              <label className="mlWide">Python executable<input value={config.python_executable} onChange={e=>common({python_executable:e.target.value})} placeholder="Full path to the model's Python environment" autoComplete="off" spellCheck={false}/><small>Leave empty to use the backend Python environment.</small></label>
              <label>Timeout (seconds)<input type="number" min="5" max="1800" value={config.worker_timeout_seconds} onChange={e=>common({worker_timeout_seconds:Number(e.target.value)})}/></label>
            </fieldset>
            {value.model_type==='classification'?<fieldset disabled={disabled}>
              <legend>Preprocessing</legend>
              <label>Input height<input type="number" min="32" max="4096" value={value.config.image_height} onChange={e=>classification({image_height:Number(e.target.value)})}/></label>
              <label>Input width<input type="number" min="32" max="4096" value={value.config.image_width} onChange={e=>classification({image_width:Number(e.target.value)})}/></label>
              <label>Pixel mean<input type="number" step="any" value={value.config.image_mean} onChange={e=>classification({image_mean:Number(e.target.value)})}/></label>
              <label>Pixel standard deviation<input type="number" min="0.000001" step="any" value={value.config.image_std_dev} onChange={e=>classification({image_std_dev:Number(e.target.value)})}/></label>
              <label>CPU threads<input type="number" min="1" max="32" value={value.config.intra_op_threads} onChange={e=>classification({intra_op_threads:Number(e.target.value)})}/></label>
              <label>Below all thresholds<select value={value.config.low_confidence_policy} onChange={e=>classification({low_confidence_policy:e.target.value as ClassificationConfig['low_confidence_policy']})}><option value="class">Highest class · script default</option><option value="WARN">Warning · review required</option></select></label>
            </fieldset>:<fieldset disabled={disabled}>
              <legend>Detection parameters</legend>
              <label>CPU threads<input type="number" min="1" max="32" value={value.config.cpu_threads} onChange={e=>detection({cpu_threads:Number(e.target.value)})}/></label>
              {modelType==='detection-tiled'?<>
                <label>Tile width<input type="number" min="32" max="4096" value={value.config.tile_width} onChange={e=>detection({tile_width:Number(e.target.value)})}/></label>
                <label>Tile height<input type="number" min="32" max="4096" value={value.config.tile_height} onChange={e=>detection({tile_height:Number(e.target.value)})}/></label>
                <label>Tile merge IoU<input type="number" min="0.01" max="1" step="0.01" value={value.config.tile_merge_iou} onChange={e=>detection({tile_merge_iou:Number(e.target.value)})}/></label>
              </>:<label>Image size<input type="number" min="32" max="4096" value={value.config.image_size} onChange={e=>detection({image_size:Number(e.target.value)})}/></label>}
              <label>Global confidence<input type="number" min="0.00001" max="1" step="0.001" value={value.config.confidence} onChange={e=>detection({confidence:Number(e.target.value)})}/></label>
              <label>IoU threshold<input type="number" min="0.01" max="1" step="0.01" value={value.config.iou} onChange={e=>detection({iou:Number(e.target.value)})}/></label>
              <label>Maximum detections<input type="number" min="1" max="10000" value={value.config.max_detections} onChange={e=>detection({max_detections:Number(e.target.value)})}/></label>
              <label>No accepted detections<select value={value.config.no_detection_status} onChange={e=>detection({no_detection_status:e.target.value as DetectionConfig['no_detection_status']})}><option value="OK">OK</option><option value="WARN">Warning</option><option value="NOK">NOK</option></select></label>
              <label>Precision<select value={String(value.config.half)} onChange={e=>detection({half:e.target.value==='true'})}><option value="false">FP32</option><option value="true">FP16 on CUDA · FP32 on CPU</option></select></label>
              {modelType!=='detection-tiled'&&<label className="mlWide mlCheck"><input type="checkbox" checked={value.config.square_input} onChange={e=>detection({square_input:e.target.checked})}/>Pad inference input to a square</label>}
              <label className="mlWide mlCheck"><input type="checkbox" checked={value.config.augment} onChange={e=>detection({augment:e.target.checked})}/>Test-time augmentation</label>
            </fieldset>}
          </div>
        </details>
      </div>:<fieldset className="mlClassParameters" disabled={disabled}>
        <legend>Class thresholds &amp; verdicts</legend>
        <p>Class indices stay in trained order.</p>
        {illuminationThresholds?.h&&illuminationThresholds.p&&
          <label>Thresholds for <select value={thresholdChannel} onChange={event=>setThresholdChannel(event.target.value as typeof thresholdChannel)}>
            <option value="h">ILL #1 · Telecentric</option>
            <option value="p">ILL #4 · Phase Contrast</option>
            <option value="fallback">Other illuminations</option>
          </select></label>}
        {value.model_type==='classification'&&(!value.config.class_mapping_confirmed||editable)&&<div className="mlClassTools">
          {!value.config.class_mapping_confirmed&&<div className="mlClassNotice"><ShieldCheck/>Confirm the trained class order before running this model.</div>}
          {editable&&<button type="button" aria-expanded={editingClassMap} onClick={()=>setEditingClassMap(!editingClassMap)}>{editingClassMap?'Done editing class mapping':'Edit class mapping'}</button>}
        </div>}
        {value.model_type==='classification'&&editingClassMap&&<div className="mlMappingControls">
          <label>Model output classes<input type="number" min="1" max="100" value={value.config.expected_output_classes} onChange={e=>classification({expected_output_classes:Number(e.target.value),class_mapping_confirmed:false})}/></label>
          <label className="mlCheck"><input type="checkbox" checked={value.config.class_mapping_confirmed} disabled={disabled||value.config.classes.length!==value.config.expected_output_classes} onChange={e=>classification({class_mapping_confirmed:e.target.checked})}/>Trained output class order verified</label>
        </div>}
        <div className={`mlClassTable ${value.model_type==='classification'&&editingClassMap?'is-classification':''}`} role="table" aria-label="Model class thresholds">
          <div className="mlClassRow mlClassTableHeading" role="row"><span role="columnheader">Class</span><span role="columnheader">Threshold</span><span role="columnheader">Verdict</span></div>
          {value.model_type==='classification'?value.config.classes.slice(start,end).map((item,slot)=>{
            const index=start+slot;
            return <div className={`mlClassRow ${editingClassMap?'mlClassRowClassification':''}`} key={index} role="row">
              {editingClassMap?<span role="cell" className="mlClassMapping" title={item.label}>
                <small>{index}</small>
                <span>
                  <input aria-label={`Output ${index} code`} maxLength={3} value={item.code} onChange={e=>classification({class_mapping_confirmed:false,classes:value.config.classes.map((c,i)=>i===index?{...c,code:e.target.value.toUpperCase()}:c)})}/>
                  <input aria-label={`Output ${index} class name`} value={item.label} onChange={e=>classification({class_mapping_confirmed:false,classes:value.config.classes.map((c,i)=>i===index?{...c,label:e.target.value}:c)})}/>
                </span>
                <button type="button" title="Remove class" aria-label={`Remove class ${item.label}`} onClick={()=>classification({class_mapping_confirmed:false,classes:value.config.classes.filter((_,i)=>i!==index)})}><X aria-hidden="true"/></button>
              </span>:<span role="cell" className="mlClassName"><b>{item.code}</b>{item.label}</span>}
              <span role="cell" data-label="Threshold"><input aria-label={`${item.label} threshold`} type="number" min="0" max="1" step="0.01" value={item.threshold} onChange={e=>classification({classes:value.config.classes.map((c,i)=>i===index?{...c,threshold:Number(e.target.value)}:c)})}/></span>
              <span role="cell" data-label="Verdict"><select aria-label={`${item.label} verdict`} value={item.outcome} onChange={e=>classification({classes:value.config.classes.map((c,i)=>i===index?{...c,outcome:e.target.value as 'OK'|'NOK'}:c)})}><option value="NOK">NOK</option><option value="OK">OK</option></select></span>
            </div>;
          }):value.config.class_order.slice(start,end).map(code=><div className="mlClassRow" key={code} role="row">
            <span role="cell"><b>{code}</b></span>
            <span role="cell"><input aria-label={`${code} threshold`} type="number" min="0" max={selectedThresholds?0.5:1} step="any" value={(selectedThresholds??value.config.thresholds)[code]} onChange={e=>updateThreshold(code,Number(e.target.value))}/></span>
            <span role="cell"><select aria-label={`${code} verdict`} value={value.config.pass_classes.includes(code)?'OK':'NOK'} onChange={e=>detection({pass_classes:e.target.value==='OK'?[...value.config.pass_classes.filter(c=>c!==code),code]:value.config.pass_classes.filter(c=>c!==code),fail_classes:e.target.value==='NOK'?[...value.config.fail_classes.filter(c=>c!==code),code]:value.config.fail_classes.filter(c=>c!==code)})}><option value="NOK">NOK</option><option value="OK">OK</option></select></span>
          </div>)}
        </div>
        {value.model_type==='classification'&&editingClassMap&&<button type="button" disabled={disabled||value.config.classes.length>=100} onClick={()=>{classification({class_mapping_confirmed:false,classes:[...value.config.classes,{code:`C${value.config.classes.length}`,label:`Class ${value.config.classes.length}`,threshold:0.5,outcome:'NOK'}]});setClassOffset(classCount);}}>Add output class</button>}
        <SettingsPagination page={page} pageSize={classPageSize} total={classCount} onPage={index=>setClassOffset(index * classPageSize)} label="Model class pages" />
      </fieldset>}
    </div>}
    <div className="mlEditorFooter">
      <p role="status" tabIndex={error?0:undefined} className={error?'is-error':''}>{error||notice||(!editable?'Setup mode and Service/Admin access required.':dirty?'Unsaved model configuration':'Only load trusted local models. Stop inspection before saving.')}</p>
      <button type="button" disabled={!editable||!dirty||loading||saving} onClick={()=>void save()}>{saving?<Loader2 className="settingsSpinner"/>:<Save/>}Save model configuration</button>
    </div>
  </div>;
}

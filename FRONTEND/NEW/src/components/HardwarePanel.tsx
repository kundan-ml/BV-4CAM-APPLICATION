'use client';

import {useCallback,useEffect,useRef,useState} from 'react';
import {Camera,Cable,Download,Loader2,Maximize2,Plug,Plus,RefreshCw,Save,ScanLine,Square,Trash2,Unplug} from 'lucide-react';
import {hardwareApi,type CameraDevice,type CameraState,type HardwareConfig,type HardwareInventory,type Illumination,type PeripheralAssignment} from '@/lib/hardware';
import type {InspectionResult} from '@/types';
import {CameraPfsPanel} from './CameraPfsPanel';
import {CameraParameterEditor} from './CameraParameterEditor';
import {CameraLiveView} from './CameraLiveView';
import {useCameraGrab} from './useCameraGrab';
import {SettingsPagination} from './SettingsPagination';
import '@/app/hardware.css';

const CHANNELS:{key:Illumination;name:string}[]=[{key:'h',name:'Telecentric'},{key:'d',name:'Dark Field'},{key:'n',name:'Diffuse Bright Field'},{key:'p',name:'Phase Contrast'}];
const CONTROLLER_PAGE_SIZE = 4;
const EMPTY:HardwareConfig={cameras:[],peripherals:[]};
type Preview={url:string;width:number;height:number;label:string;status?:string;time?:number};

export function HardwarePanel({editable,onAutomaticBlockChange}:{editable:boolean;onAutomaticBlockChange:(message:string)=>void}){
  const[inventory,setInventory]=useState<HardwareInventory|null>(null);
  const[draft,setDraft]=useState<HardwareConfig>(EMPTY);
  const[devices,setDevices]=useState<CameraDevice[]>([]);
  const[selected,setSelected]=useState('');
  const[page,setPage]=useState<'cameras'|'peripherals'>('cameras');
  const[controllerPage,setControllerPage]=useState(0);
  const[busy,setBusy]=useState('');
  const[error,setError]=useState('');
  const[notice,setNotice]=useState('');
  const[preview,setPreview]=useState<Preview|null>(null);
  const[headPreview,setHeadPreview]=useState<Preview[]>([]);
  const[captureMode,setCaptureMode]=useState<'camera'|'head'>('camera');
  const[zoomOpen,setZoomOpen]=useState(false);
  const[showPfs,setShowPfs]=useState(false);
  const[engine,setEngine]=useState<'ml'|'station'>('ml');
  const[loopStatus,setLoopStatus]=useState<'idle'|'running'|'stopping'>('idle');
  const inspectionLoop=useRef<AbortController|null>(null);
  const dirty=JSON.stringify(draft)!==JSON.stringify(inventory?.config||EMPTY);
  const controllerPageIndex = Math.min(controllerPage, Math.max(0, Math.ceil(draft.peripherals.length / CONTROLLER_PAGE_SIZE) - 1));
  const controllerStart = controllerPageIndex * CONTROLLER_PAGE_SIZE;
  const camera=draft.cameras.find(item=>item.id===selected);
  const connection=inventory?.connected[selected];
  const connected=connection?.connected===true;
  const hasConnections=Object.keys(inventory?.connected||{}).length>0;
  const live=useCameraGrab(async()=>{
    if(!camera||!connected||!editable)return;
    const frame=await hardwareApi.capture(camera.id);
    setPreview({url:hardwareApi.previewUrl(frame),width:frame.width,height:frame.height,label:`${frame.channel.toUpperCase()} · ${frame.serial}`});
  },reason=>setError(reason.message));
  const liveBusy=live.grabbing||live.snapping||live.changing;
  const disabled=!editable||!!busy||liveBusy;
  const actionsDisabled=disabled||dirty||!camera?.enabled;
  const head=camera?.head||1;
  const headCameras=draft.cameras.filter(item=>item.enabled&&item.head===head);
  const headComplete=headCameras.length===4&&new Set(headCameras.map(item=>item.channel)).size===4;
  const headConnected=headComplete&&headCameras.every(item=>inventory?.connected[item.id]?.connected);
  const captureReady=captureMode==='head'?headConnected:connected;
  const showPreviewFrame=captureReady||preview!==null||headPreview.length>0;
  const connectedCount=Object.values(inventory?.connected||{}).filter(item=>item.connected).length;
  const headHasConnections=headCameras.some(item=>inventory?.connected[item.id]);
  const headConnectedCount=headCameras.filter(item=>inventory?.connected[item.id]?.connected).length;

  useEffect(()=>{
    onAutomaticBlockChange(
      zoomOpen?'Close camera tuning before starting Automatic.':
      liveBusy?'Stop the live preview before starting Automatic.':
      loopStatus!=='idle'?'Stop the camera test loop before starting Automatic.':
      busy?'Wait for the hardware operation to finish before starting Automatic.':
      dirty?'Save the hardware assignments before starting Automatic.':'',
    );
    return()=>onAutomaticBlockChange('');
  },[busy,dirty,liveBusy,loopStatus,onAutomaticBlockChange,zoomOpen]);

  const load=useCallback(async()=>{
    const next=await hardwareApi.inventory();
    setInventory(next);setDraft(next.config);
    setSelected(previous=>next.config.cameras.some(item=>item.id===previous)?previous:next.config.cameras[0]?.id||'');
    return next;
  },[]);
  useEffect(()=>{let active=true;hardwareApi.inventory().then(next=>{if(active){setInventory(next);setDraft(next.config);setSelected(next.config.cameras[0]?.id||'');const firstHead=next.config.cameras[0]?.head;const count=next.config.cameras.filter(item=>item.enabled&&item.head===firstHead).length;if(count===4){setCaptureMode('head');setEngine('station')}}}).catch(reason=>{if(active)setError(reason instanceof Error?reason.message:'Cannot read hardware configuration')});return()=>{active=false}},[]);
  useEffect(()=>{setPreview(null);setHeadPreview([]);setShowPfs(false)},[selected]);
  useEffect(()=>()=>{inspectionLoop.current?.abort()},[]);
  useEffect(()=>{if(!editable||!connected)live.stop()},[editable,connected]);
  useEffect(()=>{
    if(!editable&&inspectionLoop.current){
      inspectionLoop.current.abort();
      setLoopStatus('stopping');
    }
  },[editable]);

  async function run(label:string,operation:()=>Promise<void>){
    if(busy)return;
    setBusy(label);setError('');setNotice('');
    try{await operation()}catch(reason){setError(reason instanceof Error?reason.message:'Hardware operation failed')}finally{setBusy('')}
  }
  function updateCamera(patch:Partial<NonNullable<typeof camera>>){setDraft(value=>({...value,cameras:value.cameras.map(item=>item.id===selected?{...item,...patch}:item)}))}
  function updateConnection(id:string,value:CameraState){
    setInventory(current=>current?{...current,connected:{...current.connected,[id]:value}}:current);
  }
  function addCamera(serial=''){
    if(disabled||hasConnections||draft.cameras.length>=16)return;
    const device=devices.find(item=>item.serial===serial);
    const id=`camera-${crypto.randomUUID().slice(0,8)}`;
    const next={id,name:device?.name||`Camera ${draft.cameras.length+1}`,serial:serial||'',channel:'n' as Illumination,head:1,enabled:true};
    setDraft(value=>({...value,cameras:[...value.cameras,next]}));setSelected(id);setPreview(null);
  }
  function removeCamera(){
    const remaining=draft.cameras.filter(item=>item.id!==selected);
    setDraft(value=>({...value,cameras:remaining}));
    setSelected(remaining[0]?.id||'');
  }
  function changePeripheral(id:string,patch:Partial<PeripheralAssignment>){setDraft(value=>({...value,peripherals:value.peripherals.map(item=>item.id===id?{...item,...patch}:item)}))}
  async function loadProfile(){
    const {profiles}=await hardwareApi.profiles();const profile=profiles[0];
    if(!profile)throw Error('No camera profile is available');
    const heads=new Set(profile.cameras.map(item=>item.head));
    const otherHeads=draft.cameras.filter(item=>!heads.has(item.head));
    if(otherHeads.some(item=>profile.cameras.some(camera=>camera.id===item.id||camera.serial===item.serial)))throw Error('This profile conflicts with an assignment on another head. Review camera serials and IDs first.');
    setDraft(value=>({...value,cameras:[...profile.cameras,...otherHeads]}));
    setSelected(profile.cameras[0]?.id||'');setCaptureMode('head');setEngine('station');setPreview(null);setHeadPreview([]);
    setNotice('Head 1 mapping loaded as a draft. Review serials and save assignments; other heads, controllers and network IPs are unchanged.');
  }
  async function refreshConnections(operation:()=>Promise<unknown>){try{await operation()}finally{await load()}}
  async function snap(){
    setPreview(null);setHeadPreview([]);
    if(captureMode==='head'){
      const group=await hardwareApi.captureHead(head);
      setHeadPreview(group.frames.map(frame=>({url:hardwareApi.previewUrl(frame),width:frame.width,height:frame.height,label:`${CHANNELS.find(item=>item.key===frame.channel)?.name} · ${frame.serial}`})));
      setNotice(`Head ${head}: 4 actual images · ${group.capture_span_ms.toFixed(0)} ms capture span. WT History is unchanged.`);
    }else{
      const frame=await hardwareApi.capture(camera!.id);
      setPreview({url:hardwareApi.previewUrl(frame),width:frame.width,height:frame.height,label:`${frame.channel.toUpperCase()} · ${frame.serial}`});
      setNotice('Preview captured. WT History is unchanged.');
    }
  }
  function displayInspection(result:InspectionResult,completed?:number){
    const frames=result.channels.map(row=>{
      const assignment=draft.cameras.find(item=>item.head===head&&item.channel===row.channel);
      const state=assignment?inventory?.connected[assignment.id]:undefined;
      return {url:`/api/image?datasetId=${encodeURIComponent(result.dataset_id)}&sampleId=${encodeURIComponent(result.sample_id)}&channel=${row.channel}`,width:Number(row.measurements.width_px||state?.width||0),height:Number(row.measurements.height_px||state?.height||0),label:`${CHANNELS.find(item=>item.key===row.channel)?.name} · P${result.position}`,status:row.status,time:row.elapsed_ms};
    });
    if(captureMode==='head')setHeadPreview(frames);else setPreview(frames[0]||null);
    const summary=`P${result.position}: ${result.status} · ${result.channels[0]?.elapsed_ms?.toFixed(1)||'—'} ms inspection.`;
    setNotice(completed===undefined?`${summary} ${captureMode==='head'?'Four images saved as one lens; dashboard updated.':'Only this illumination was inspected; dashboard updated.'}`:`Loop running · ${completed} completed. ${summary}`);
    window.dispatchEvent(new Event('lens-hardware-inspected'));
  }
  async function inspect(){
    setPreview(null);setHeadPreview([]);
    const result=captureMode==='head'?await hardwareApi.inspectHead(head,engine):await hardwareApi.inspect(camera!.id,engine);
    displayInspection(result);
  }
  async function inspectHeadLoop(){
    if(inspectionLoop.current||actionsDisabled||!headConnected)return;
    const controller=new AbortController();
    inspectionLoop.current=controller;
    setLoopStatus('running');
    setHeadPreview([]);
    try{
      await run('Inspecting head in loop',async()=>{
        let completed=0;
        // Stop prevents new requests. An accepted inspection still saves its result.
        while(!controller.signal.aborted){
          const result=await hardwareApi.inspectHead(head,engine);
          displayInspection(result,++completed);
        }
        setNotice(`Loop stopped · ${completed} inspection(s) completed.`);
      });
    }finally{
      inspectionLoop.current=null;
      setLoopStatus('idle');
    }
  }
  function stopHeadLoop(){
    inspectionLoop.current?.abort();
    setLoopStatus('stopping');
    setNotice('Stopping after the current inspection finishes…');
  }

  return <section className="hardwarePanel" aria-label="Hardware commissioning">
    <header className="hardwareToolbar">
      <h3><Cable/>Hardware</h3>
      <nav className="hardwarePageTabs" aria-label="Hardware categories">
        <button type="button" aria-pressed={page==='cameras'} onClick={()=>setPage('cameras')}>Cameras</button>
        <button type="button" aria-pressed={page==='peripherals'} disabled={loopStatus!=='idle'||liveBusy} onClick={()=>setPage('peripherals')}>Controllers</button>
      </nav>
      <div className="hardwareToolbarActions">
        <button type="button" disabled={disabled||dirty} onClick={()=>void run('Refreshing',async()=>{await load()})} aria-label="Refresh hardware"><RefreshCw/></button>
        <button type="button" disabled={disabled||hasConnections||!dirty} className="hardwarePrimary" onClick={()=>void run('Saving',async()=>{const next=await hardwareApi.save(draft);setInventory(next);setDraft(next.config);setNotice('Hardware assignments saved on this PC.')})}><Save/>Save assignments</button>
      </div>
    </header>

    <div className="hardwareContent" data-page={page}>
      {page==='cameras'?<>
        <div className="hardwareCameraInventory">
          <div className="hardwareDiscovery">
            <button type="button" disabled={disabled} onClick={()=>void run('Discovering',async()=>{const next=await hardwareApi.discover();setDevices(next.devices);setNotice(next.devices.length?`${next.devices.length} local camera(s) discovered.`:'No cameras found. Check pylon, cabling and the camera network adapter.')} )}><ScanLine/>Discover</button>
            <select aria-label="Discovered cameras" value="" disabled={disabled||hasConnections} onChange={event=>addCamera(event.target.value)}>
              <option value="">Assign discovered camera…</option>
              {devices.filter(device=>!draft.cameras.some(item=>item.serial===device.serial)).map(device=>
                <option key={device.serial} value={device.serial}>{device.serial} · {device.model}{device.ip?` · ${device.ip}`:''}</option>)}
            </select>
            <button type="button" disabled={disabled||hasConnections||draft.cameras.length>=16} onClick={()=>addCamera()}><Plus/>Manual</button>
            <button type="button" disabled={disabled||hasConnections} onClick={()=>void run('Loading setup',loadProfile)}>Load 4-camera setup</button>
            <span>{draft.cameras.length} assigned · {connectedCount} connected</span>
          </div>
          {draft.cameras.length>0&&<div className="hardwareCameraStrip" aria-label="Assigned cameras">
            {draft.cameras.length>4?<label className="hardwareCameraSelect">
              Assigned camera
              <select value={selected} disabled={!!busy||liveBusy} onChange={event=>setSelected(event.target.value)}>
                {draft.cameras.map(item=><option key={item.id} value={item.id}>{item.name} · H{item.head} / {item.channel.toUpperCase()}{inventory?.connected[item.id]?.connected?' · Connected':''}</option>)}
              </select>
            </label>:draft.cameras.map(item=><button type="button" key={item.id} title={item.name} aria-pressed={selected===item.id}
              disabled={!!busy||liveBusy} onClick={()=>setSelected(item.id)}>
              <i className={inventory?.connected[item.id]?.connected?'is-connected':''}/><b>{item.name}</b><small>H{item.head} · {item.channel.toUpperCase()}</small>
            </button>)}
          </div>}
        </div>
        {camera?<div className="hardwareBody">
          <section className="hardwareControls" aria-label="Camera setup">
              <div className="hardwareControlHeading"><Camera/><b>{connected?'Connected':'Not connected'}</b><span>{connection?`${connection.width} × ${connection.height}`:'Basler / pylon'}</span><button type="button" aria-label="Remove camera assignment" disabled={disabled||hasConnections} onClick={removeCamera}><Trash2/></button></div>
              {!connected?<fieldset disabled={disabled||hasConnections} className="hardwareAssignments">
                <label>Name<input value={camera.name} maxLength={80} onChange={event=>updateCamera({name:event.target.value})}/></label>
                <label>Camera serial<input value={camera.serial} placeholder="25510735" maxLength={80} onChange={event=>updateCamera({serial:event.target.value.trim()})}/></label>
                <label>Illumination<select value={camera.channel} onChange={event=>updateCamera({channel:event.target.value as Illumination})}>{CHANNELS.map(channel=><option key={channel.key} value={channel.key}>{channel.name} ({channel.key})</option>)}</select></label>
                <label>Head<select value={camera.head} onChange={event=>updateCamera({head:Number(event.target.value)})}>{[1,2,3,4].map(head=><option key={head} value={head}>Head {head}</option>)}</select></label>
              </fieldset>:<p className="hardwareConnectedAssignment">{camera.serial} · Head {camera.head}<b>{CHANNELS.find(item=>item.key===camera.channel)?.name} ({camera.channel})</b></p>}
              <div className="hardwareConnection"><button type="button" className="hardwarePrimary" disabled={actionsDisabled||(captureMode==='head'?(!headComplete||headConnected):connected)} onClick={()=>void run('Connecting',async()=>{await refreshConnections(()=>captureMode==='head'?hardwareApi.connectHead(head):hardwareApi.connect(camera.id));setNotice('Connected for test snapshots. No PLC trigger is sent. Close pylon Viewer if a camera is in use.')})}><Plug/>{captureMode==='head'?'Connect head':'Connect'}</button><button type="button" disabled={disabled||(captureMode==='head'?!headHasConnections:!connection)} onClick={()=>void run('Disconnecting',async()=>{await refreshConnections(()=>captureMode==='head'?hardwareApi.disconnectHead(head):hardwareApi.disconnect(camera.id));setPreview(null);setHeadPreview([]);setNotice('Camera connection(s) released.')})}><Unplug/>{captureMode==='head'?'Disconnect head':'Disconnect'}</button></div>
              {connection?.connected&&<>
                {captureMode==='camera'&&<nav className="hardwareParameterTabs" aria-label="Camera controls">
                  <button type="button" aria-pressed={!showPfs} onClick={()=>setShowPfs(false)}>Parameters</button>
                  <button type="button" aria-pressed={showPfs} onClick={()=>setShowPfs(true)}>PFS backup</button>
                </nav>}
                <div hidden={captureMode==='camera'&&showPfs}>
                  <CameraParameterEditor camera={connection} editable={editable&&!busy&&!dirty&&camera.enabled} busy={live.changing} compact={captureMode==='head'}
                    onApply={parameters=>void live.change(async()=>{
                      setError('');
                      updateConnection(camera.id,await hardwareApi.configure(camera.id,parameters));
                      setNotice('Parameters applied to the connected camera.');
                    })}/>
                </div>
                {captureMode==='camera'&&<div hidden={!showPfs}><CameraPfsPanel key={camera.id} camera={camera} disabled={actionsDisabled} onApplied={load}/></div>}
              </>}
          </section>
          <section className="hardwarePreviewColumn" aria-label="Camera capture">
            <div className="hardwareCaptureMode" aria-label="Capture mode"><button type="button" aria-pressed={captureMode==='head'} disabled={disabled} onClick={()=>{setCaptureMode('head');setEngine('station');setPreview(null);setHeadPreview([])}}>4-camera head</button><button type="button" aria-pressed={captureMode==='camera'} disabled={disabled} onClick={()=>{setCaptureMode('camera');setEngine('ml');setPreview(null);setHeadPreview([])}}>Single camera</button><span>Head {head} · {headConnectedCount}/4 connected</span></div>
            {showPreviewFrame?<div className="hardwarePreview" aria-label="Camera image preview">
              {headPreview.length>0?<div className="hardwarePreviewGroup">
                {headPreview.map(frame=><figure key={frame.url} title={`${frame.label} · ${frame.width} × ${frame.height}`}>
                  <img src={frame.url} alt={`${frame.label} full camera image`} onError={()=>{setError('Head preview expired or is unavailable. Capture a fresh set.');setHeadPreview([])}}/>
                  <figcaption className="hardwarePreviewLabel">{frame.label}</figcaption>
                  {frame.status&&<b className={`hardwareVerdict is-${frame.status.toLowerCase()}`}>{frame.status}</b>}
                </figure>)}
              </div>:preview?<>
                <img src={preview.url} alt={`${preview.label} full camera image`} onError={()=>{setError('Camera preview expired or is unavailable. Capture again.');setPreview(null)}}/>
                <span className="hardwarePreviewLabel">{preview.label} · {preview.width} × {preview.height}</span>
                {preview.status&&<b className={`hardwareVerdict is-${preview.status.toLowerCase()}`}>{preview.status}</b>}
              </>:<div className="hardwareEmpty"><Camera/><b>{captureMode==='head'?'Head preview':'Camera preview'}</b><span>{captureMode==='head'?'Select Snap head to capture all four illuminations.':'Select Grab preview or Snap to see the camera image.'}</span></div>}
              {busy&&(loopStatus==='idle'||!headPreview.length)&&<div className="hardwareWorking"><Loader2/>{busy}…</div>}
            </div>:<div className="hardwareCaptureHint">
              <Camera aria-hidden="true"/>
              <span>{captureMode==='head'?'Connect the four assigned cameras to preview this head.':'Connect the selected camera to preview an image.'}</span>
            </div>}
            <div className="hardwareCaptureActions">
              <label className="hardwareCaptureEngine">
                Test engine
                <select aria-label="Camera test engine" value={engine} disabled={disabled} onChange={event=>setEngine(event.target.value as 'ml'|'station')}>
                  <option value="ml">Selected ML model</option>
                  <option value="station">Station engine</option>
                </select>
              </label>
              <button type="button" className="hardwarePrimary" disabled={actionsDisabled||!captureReady} onClick={()=>void run('Inspecting',inspect)}><ScanLine/>{captureMode==='head'?'Inspect head':'Snap & inspect'}</button>
              <div className="hardwareCaptureTools">
                <button type="button" disabled={actionsDisabled||!connected} onClick={()=>setZoomOpen(true)}><Maximize2/>Zoom &amp; tune</button>
                {captureMode==='camera'&&<button type="button" disabled={!live.grabbing&&(actionsDisabled||!connected)} onClick={()=>{
                  if(live.grabbing){live.stop();return}
                  setError('');setNotice('');void live.start();
                }}><Camera/>{live.grabbing?'Stop grab':'Grab preview'}</button>}
                <button type="button" disabled={actionsDisabled||!captureReady} onClick={()=>void run('Capturing',snap)}><Camera/>{captureMode==='head'?'Snap head':'Snap'}</button>
                {captureMode==='head'&&<button
                  type="button"
                  disabled={loopStatus==='stopping'||(loopStatus==='idle'&&(actionsDisabled||!captureReady))}
                  onClick={loopStatus==='idle'?()=>void inspectHeadLoop():stopHeadLoop}
                >
                  {loopStatus==='idle'?<><RefreshCw/>Inspect in loop</>:<><Square/>{loopStatus==='stopping'?'Stopping…':'Stop loop'}</>}
                </button>}
                {captureMode==='camera'&&(preview
                  ?<a href={preview.url} download={`camera-${camera.serial||'preview'}.png`}><Download/>Save image</a>
                  :<button type="button" disabled><Download/>Save image</button>)}
              </div>
            </div>
            <p className="hardwareScope">{captureMode==='head'?<>Diffuse triggers the other illuminations. Each inspection uses one WT position.</>:<>HALCON and combined inspection require all four inputs. Use a model trained for <b>{camera.channel.toUpperCase()}</b>.</>}</p>
          </section>
        </div>:<div className="hardwareCaptureHint">
          <Camera aria-hidden="true"/>
          <span>{draft.cameras.length?'Select a camera assignment.':inventory?'Discover cameras, enter a serial number, or load the four-camera setup above.':error?'Camera assignments are unavailable. Refresh hardware to try again.':'Loading camera assignments…'}</span>
        </div>}
      </>:<div className="hardwarePeripheralBody">
        <div className="hardwarePeripheralHeading"><div><h4>Controller inventory</h4><p>Controller assignments require a supported adapter and safety interlocks before physical control.</p></div><button type="button" disabled={disabled||draft.peripherals.length>=12} onClick={()=>{setControllerPage(Math.floor(draft.peripherals.length / CONTROLLER_PAGE_SIZE));setDraft(value=>({...value,peripherals:[...value.peripherals,{id:`device-${crypto.randomUUID().slice(0,8)}`,name:'New controller',kind:'plc',address:'',protocol:'',enabled:false}]}));}}><Plus/>Add device</button></div>
        {!draft.peripherals.length&&<div className="hardwareCaptureHint"><Cable aria-hidden="true"/><span>No PLC, trigger box, or lighting controllers are assigned.</span></div>}
        <div className="hardwarePeripheralList">{draft.peripherals.slice(controllerStart,controllerStart+CONTROLLER_PAGE_SIZE).map(item=><div className="hardwarePeripheral" key={item.id}><label>Name<input value={item.name} disabled={disabled} onChange={event=>changePeripheral(item.id,{name:event.target.value})}/></label><label>Device type<select value={item.kind} disabled={disabled} onChange={event=>changePeripheral(item.id,{kind:event.target.value as PeripheralAssignment['kind']})}><option value="plc">PLC</option><option value="lighting">Lighting controller</option><option value="trigger">Trigger box</option></select></label><label>Address / AMS Net ID<input value={item.address} disabled={disabled} onChange={event=>changePeripheral(item.id,{address:event.target.value})}/></label><label>Protocol / model<input value={item.protocol} disabled={disabled} onChange={event=>changePeripheral(item.id,{protocol:event.target.value})}/></label><span className="hardwarePending">Adapter required</span><button type="button" disabled={disabled} aria-label={`Remove ${item.name}`} onClick={()=>setDraft(value=>({...value,peripherals:value.peripherals.filter(device=>device.id!==item.id)}))}><Trash2/></button></div>)}</div>
        <SettingsPagination page={controllerPageIndex} pageSize={CONTROLLER_PAGE_SIZE} total={draft.peripherals.length} onPage={setControllerPage} label="Controller pages" />
      </div>}
    </div>
    <div className={`hardwareMessage ${error?'is-error':''}`} role="status" aria-live="polite">{error||notice||(live.grabbing?'Grabbing fresh camera frames.':busy?`${busy}…`:dirty?'Save assignments before connecting.':!editable?'Setup + Service / Administrator access required.':'Close pylon Viewer’s camera connection before connecting here. No PLC or LED output is enabled.')}</div>
    {zoomOpen&&camera&&connection?.connected&&<CameraLiveView camera={camera} connection={connection} editable={!actionsDisabled}
      preview={captureMode==='camera'?preview?.url:undefined} onUpdate={value=>updateConnection(camera.id,value)} onClose={()=>setZoomOpen(false)}/>}
  </section>;
}

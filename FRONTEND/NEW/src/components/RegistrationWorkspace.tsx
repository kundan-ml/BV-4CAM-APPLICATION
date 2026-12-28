'use client';

import {useEffect,useRef,useState} from 'react';
import {Camera,Download,FileImage,FolderOpen,ImagePlus,Loader2,Minus,Play,Plus,RotateCcw,Save,Square,X} from 'lucide-react';
import {API,ApiRequestError,api,previewUrl} from '@/lib/api';
import {hardwareApi,type FocusCameraInventory} from '@/lib/hardware';
import {createLocalImagePreview,downloadLocalImage} from '@/lib/local-image-preview';
import {ILLUMINATION_IMAGE_PATTERN as ACCEPTED,mapIlluminationImages} from '@/lib/illumination-images';
import {localImageArchive} from '@/lib/lens-snapshot';
import {downloadBlob,openImageWindow} from '@/lib/image-window';
import type {CameraCalibration,LiveRegistrationVerification,RegistrationMethod,SystemInfo} from '@/types';
import {hasServiceAccess} from '@/lib/permissions';
import {BackendFolderPicker} from './FilterPickerDialog';
import {FIT_VIEW,RegistrationPreviewFrame,zoomRegistration} from './RegistrationPreviewFrame';
import {useCameraGrab} from './useCameraGrab';

type Channel='h'|'p'|'d'|'n';
type ChannelFiles=Partial<Record<Channel,File>>;
type ChannelUrls=Partial<Record<Channel,string>>;
type Review='raw'|'aligned'|'overlay';
type GridFolder=Awaited<ReturnType<typeof api.registrationSourceFolder>>;
type GridSource={datasetId:string;sampleId:string;name:string};
type LiveSet={head:number;urls:ChannelUrls;review:Review;time:string};

const EMPTY_FILES:ChannelFiles={};
const CHANNELS=[
  {key:'h',label:'Telecentric Brightfield',short:'TBF'},
  {key:'p',label:'Phase Contrast',short:'PC'},
  {key:'d',label:'Dark Field',short:'DF'},
  {key:'n',label:'Diffuse Brightfield',short:'DBF'},
] as const;

const errorText=(error:unknown)=>error instanceof Error?error.message:String(error);
const sourceFor=(result:CameraCalibration):GridSource=>({datasetId:result.dataset_id,sampleId:result.sample_id,name:'Calibration capture'});
const formatNumber=(value:number|null|undefined,precision=3)=>value!=null&&Number.isFinite(value)?value.toFixed(precision):'—';
const px=formatNumber;

export function RegistrationWorkspace({onClose}:{onClose:()=>void}){
  const [head,setHead]=useState(1);
  const [headCount,setHeadCount]=useState(4);
  const [mobileView,setMobileView]=useState<'images'|'details'>('images');
  const [filesByHead,setFilesByHead]=useState<Record<number,ChannelFiles>>({});
  const [sourceByHead,setSourceByHead]=useState<Record<number,GridSource>>({});
  const [previews,setPreviews]=useState<ChannelUrls>({});
  const [failed,setFailed]=useState<ChannelUrls>({});
  const [system,setSystem]=useState<SystemInfo|null>(null);
  const [inventory,setInventory]=useState<FocusCameraInventory|null>(null);
  const [results,setResults]=useState<Record<number,CameraCalibration>>({});
  const [busy,setBusy]=useState<string|null>(null);
  const [notice,setNotice]=useState('Load four images of the square-grid target.');
  const [mode,setMode]=useState<'images'|'live'>('images');
  const [method,setMethod]=useState<RegistrationMethod>('optical');
  const [review,setReview]=useState<Review>('raw');
  const [view,setView]=useState(FIT_VIEW);
  const [liveSet,setLiveSet]=useState<LiveSet|null>(null);
  const [verification,setVerification]=useState<LiveRegistrationVerification|null>(null);
  const [folderPath,setFolderPath]=useState('');
  const [folder,setFolder]=useState<GridFolder|null>(null);
  const [folderOpen,setFolderOpen]=useState(false);
  const [folderList,setFolderList]=useState<Awaited<ReturnType<typeof api.localFolders>>|null>(null);
  const [folderBusy,setFolderBusy]=useState(false);
  const [folderError,setFolderError]=useState('');
  const inputRefs=useRef<Partial<Record<Channel,HTMLInputElement|null>>>({});
  const batchInputRef=useRef<HTMLInputElement|null>(null);
  const clickedChannelRef=useRef<Channel>('h');
  const previewRequest=useRef<AbortController|null>(null);
  const liveAnalysis=useRef(false);
  const sourceVersion=useRef(0);
  const mounted=useRef(true);
  const files=filesByHead[head]||EMPTY_FILES;
  const source=sourceByHead[head];
  const result=results[head];
  const sourceMatches=!!result&&source?.datasetId===result.dataset_id&&source.sampleId===result.sample_id;
  const canCompare=!!result&&(mode==='live'||sourceMatches);
  const activeReview=canCompare?review:'raw';
  const headCameras=inventory?.config.cameras.filter(camera=>camera.enabled&&camera.head===head)||[];
  const connected=headCameras.length===4&&new Set(headCameras.map(camera=>camera.channel)).size===4
    &&headCameras.every(camera=>inventory?.connected[camera.id]?.connected);
  const ready=mode==='live'?connected:!!source||CHANNELS.every(channel=>!!files[channel.key]);

  const live=useCameraGrab(capturePreview,error=>setNotice(error.message));
  useEffect(()=>{
    mounted.current=true;
    const previousBody=document.body.style.overflow,previousRoot=document.documentElement.style.overflow;
    document.body.style.overflow='hidden';
    document.documentElement.style.overflow='hidden';
    return()=>{
      mounted.current=false;
      previewRequest.current?.abort();
      document.body.style.overflow=previousBody;
      document.documentElement.style.overflow=previousRoot;
    };
  },[]);
  useEffect(()=>()=>{Object.values(liveSet?.urls||{}).forEach(url=>URL.revokeObjectURL(url));},[liveSet]);

  useEffect(()=>{
    let active=true;
    const openingVersion=sourceVersion.current;
    void Promise.allSettled([api.system(),api.registrationCalibration(head),api.getCameraSystem(),hardwareApi.focusCameras()]).then(([systemState,current,cameraState,cameras])=>{
      if(!active)return;
      if(systemState.status==='fulfilled')setSystem(systemState.value);
      if(cameraState.status==='fulfilled'&&Number.isInteger(cameraState.value?.head_count))setHeadCount(cameraState.value.head_count);
      if(cameras.status==='fulfilled')setInventory(cameras.value);
      if(current.status==='fulfilled'&&current.value.calibration_status==='measured-grid'&&current.value.run_id){
        const saved=current.value as CameraCalibration;
        setResults(previous=>previous[head]?previous:{...previous,[head]:saved});
        if(sourceVersion.current===openingVersion){
          setSourceByHead(previous=>previous[head]||filesByHead[head]?previous:{...previous,[head]:sourceFor(saved)});
        }
      }
    });
    return()=>{active=false};
  },[head]);

  useEffect(()=>{
    const controller=new AbortController();
    const urls:string[]=[];
    setPreviews({});
    for(const channel of CHANNELS){
      const file=files[channel.key];
      if(!file)continue;
      void createLocalImagePreview(file,controller.signal).then(url=>{
        if(controller.signal.aborted){URL.revokeObjectURL(url);return}
        urls.push(url);
        setPreviews(current=>({...current,[channel.key]:url}));
      }).catch(error=>{
        if(!controller.signal.aborted)setNotice(errorText(error));
      });
    }
    return()=>{controller.abort();urls.forEach(url=>URL.revokeObjectURL(url))};
  },[files]);

  async function capturePreview(){
    const controller=new AbortController();
    previewRequest.current=controller;
    const urls:ChannelUrls={};
    try{
      const captured=await hardwareApi.captureHead(head);
      const frames=captured.frames;
      if(frames.length!==4||new Set(frames.map(frame=>frame.channel)).size!==4)throw new Error('The camera head did not return all four illuminations.');
      const reference=frames.find(frame=>frame.channel==='h')!;
      await Promise.allSettled(frames.map(async frame=>{
        const path=result&&activeReview!=='raw'
          ?`${API}/registration/live-preview/${head}/${encodeURIComponent(frame.camera_id)}.png?run_id=${result.run_id}&sequence=${frame.sequence}${activeReview==='overlay'?`&reference_sequence=${reference.sequence}`:''}`
          :hardwareApi.previewUrl(frame);
        const response=await fetch(path,{cache:'no-store',signal:controller.signal});
        if(!response.ok){
          const error=await response.json().catch(()=>null);
          throw new Error(error?.detail||'A live frame could not be loaded.');
        }
        const url=URL.createObjectURL(await response.blob());
        urls[frame.channel]=url;
        const image=new Image();
        image.src=url;
        await image.decode();
      })).then(settled=>{
        const failure=settled.find(item=>item.status==='rejected');
        if(failure?.status==='rejected')throw failure.reason;
      });
      if(!mounted.current||controller.signal.aborted){
        Object.values(urls).forEach(url=>URL.revokeObjectURL(url));
      }else{
        setLiveSet({head,urls,review:activeReview,time:reference.captured_at});
      }
    }catch(error){
      Object.values(urls).forEach(url=>URL.revokeObjectURL(url));
      if(controller.signal.aborted||(liveAnalysis.current&&(error instanceof ApiRequestError&&error.status===409||/preview expired/i.test(errorText(error)))))return;
      throw error;
    }finally{
      if(previewRequest.current===controller)previewRequest.current=null;
    }
  }

  function resetSource(){
    sourceVersion.current++;
    setSourceByHead(previous=>{const next={...previous};delete next[head];return next});
    setFailed({});
    setReview('raw');
    setView(FIT_VIEW);
    setMode('images');
  }

  function chooseFile(channel:Channel,file?:File){
    if(!file||busy)return;
    if(!ACCEPTED.test(file.name)){setNotice('BMP or TIFF images only.');return}
    resetSource();
    setFolder(null);
    setFilesByHead(current=>({...current,[head]:{...(current[head]||{}),[channel]:file}}));
    setNotice(`${CHANNELS.find(item=>item.key===channel)?.short} loaded.`);
  }

  function chooseCanvasFiles(selected:FileList|null){
    if(!selected?.length||busy)return;
    const chosen=Array.from(selected);
    if(chosen.length===1){chooseFile(clickedChannelRef.current,chosen[0]);return}
    const mapping=mapIlluminationImages(chosen);
    if(!mapping.ok){setNotice(mapping.message);return}
    resetSource();
    setFolder(null);
    setFilesByHead(current=>({...current,[head]:mapping.images}));
    const missing=CHANNELS.filter(channel=>!mapping.images[channel.key]).map(channel=>channel.short);
    setNotice(missing.length?`Add ${missing.join(', ')} to complete the grid set.`:'Four illuminations loaded. Ready to register.');
  }

  function selectFolderSet(folder:GridFolder,id:string){
    const entry=folder.sets.find(item=>item.id===id);
    if(!entry)return;
    resetSource();
    setFilesByHead(previous=>({...previous,[head]:{}}));
    setSourceByHead(previous=>({...previous,[head]:{datasetId:folder.dataset_id,sampleId:id,name:entry.name}}));
    setNotice(`Grid set ${entry.name} loaded.`);
  }

  async function loadFolder(path:string){
    setBusy('Reading grid sets');
    try{
      const loaded=await api.registrationSourceFolder(path.trim());
      setFolder(loaded);
      selectFolderSet(loaded,loaded.sets[0].id);
    }catch(error){setNotice(errorText(error))}
    finally{setBusy(null)}
  }

  async function browseFolder(path?:string){
    setFolderOpen(true);setFolderBusy(true);setFolderError('');
    try{setFolderList(await api.localFolders(path))}
    catch(error){setFolderError(errorText(error))}
    finally{setFolderBusy(false)}
  }

  async function runRegistration(){
    if(!ready||busy||system?.mode!=='SETUP')return;
    try{
      let measured:CameraCalibration;
      if(mode==='live'){
        setBusy('Measuring live calibration grid');
        liveAnalysis.current=true;
        measured=await api.calibrateLiveRegistration(head,method);
      }else{
        let input=source;
        if(!input){
          setBusy('Uploading four images');
          const complete=Object.fromEntries(CHANNELS.map(channel=>[channel.key,files[channel.key]])) as Record<Channel,File>;
          const dataset=await api.uploadRegistrationImages(complete,head);
          const sample=dataset.samples[0];
          if(dataset.sample_count!==1||!sample)throw new Error('Could not group the four uploaded images into one grid set.');
          input={datasetId:dataset.id,sampleId:sample.id,name:'Uploaded grid'};
          setSourceByHead(previous=>({...previous,[head]:input!}));
        }
        setBusy('Measuring grid alignment');
        measured=await api.calibrateRegistration(input.datasetId,input.sampleId,head,method);
      }
      setResults(previous=>({...previous,[head]:measured}));
      setVerification(null);
      if(mode==='live')setSourceByHead(previous=>({...previous,[head]:sourceFor(measured)}));
      setReview('aligned');
      setNotice('Registration complete. Review the held-out errors and switch to Overlay to inspect alignment.');
    }catch(error){setNotice(errorText(error))}
    finally{setBusy(null);liveAnalysis.current=false}
  }

  async function verifyLive(){
    if(!result||!connected||busy||system?.mode!=='SETUP')return;
    setBusy('Verifying a fresh grid capture');
    liveAnalysis.current=true;
    setVerification(null);
    try{
      const inspected=await api.verifyLiveRegistration(head,result.run_id);
      setVerification(inspected);
      setNotice('Live verification complete. Review the measured pixel errors against your alignment tolerance.');
    }catch(error){setNotice(errorText(error))}
    finally{setBusy(null);liveAnalysis.current=false}
  }

  async function switchToSetup(){
    setBusy('Switching mode');
    try{await api.setMode('SETUP');setSystem(await api.system());setNotice('Setup mode ready.')}
    catch(error){setNotice(errorText(error))}
    finally{setBusy(null)}
  }

  async function connectHead(){
    setBusy('Connecting camera head');
    try{setInventory(await hardwareApi.connectHead(head));setNotice('Head connected. Start live preview with the grid in view.')}
    catch(error){setNotice(errorText(error))}
    finally{setBusy(null)}
  }

  async function save(destination:'Outbox'|'Inbox'){
    if(!result||busy||!canCompare)return;
    if(destination==='Inbox'&&!window.confirm(`Replace the review registration for head ${head}? The previous Inbox file will be archived.`))return;
    setBusy(`Saving to ${destination}`);
    try{
      await (destination==='Outbox'?api.registrationOutbox(head):api.registrationInbox(head));
      setNotice(`Head ${head} registration saved to ${destination} for review.`);
    }catch(error){setNotice(errorText(error))}
    finally{setBusy(null)}
  }

  function showSource(value:'images'|'live'){
    if(value==='images'){live.stop();previewRequest.current?.abort();setLiveSet(null)}
    setMode(value);
    setFailed({});
  }

  function showHead(value:number){
    setHead(value);setFolder(null);setMode('images');setReview('raw');setView(FIT_VIEW);setLiveSet(null);setFailed({});
  }

  function imageUrl(channel:Channel){
    if(mode==='live')return liveSet?.head===head?liveSet.urls[channel]:undefined;
    if(source&&result&&activeReview!=='raw'){
      return `${API}/registration/aligned/${head}/${channel}.png?run_id=${result.run_id}&overlay=${activeReview==='overlay'}`;
    }
    return source?previewUrl(source.datasetId,source.sampleId,channel):previews[channel];
  }

  const close=()=>{live.stop();onClose()};
  const showResult=mode==='live'||sourceMatches;
  const liveVerification=mode==='live'&&verification?.run_id===result?.run_id?verification:null;
  const shownReview=mode==='live'?liveSet?.review||'raw':activeReview;
  const inSetup=system?.mode==='SETUP';
  return <div className="registrationModal" role="dialog" aria-modal="true" aria-label="Camera registration" onPointerDown={event=>{if(event.target===event.currentTarget)close()}}>
    <div className="registrationWindow">
      <header className="registrationHeader">
        <span className="registrationHeaderIcon"><Camera/></span>
        <div><h2>Camera Registration</h2></div>
        <span className="registrationOffline"><i/>{live.grabbing?'Live preview':inSetup?'Setup':'Offline review'}</span>
        <button className="registrationIconButton" onClick={close} aria-label="Close registration"><X/></button>
      </header>

      <nav className="registrationHeadTabs" aria-label="Camera head">
        {Array.from({length:headCount},(_,index)=>index+1).map(value=>{
          const count=sourceByHead[value]?4:CHANNELS.filter(channel=>filesByHead[value]?.[channel.key]).length;
          return <button key={value} type="button" disabled={!!busy||live.grabbing||live.snapping} className={head===value?'active':''} aria-current={head===value?'true':undefined} aria-label={`Head ${value}, ${count} of 4 images ready`} onClick={()=>showHead(value)}>
            <span className="registrationHeadNumber">{String(value).padStart(2,'0')}</span>
            <span className="registrationHeadLabel"><b>Head {value}</b><small>{count===4?'Ready':`${count} / 4 images`}</small></span>
            <span className="registrationHeadProgress" aria-hidden="true">{CHANNELS.map(channel=><i key={channel.key} className={sourceByHead[value]||filesByHead[value]?.[channel.key]?'filled':''}/>)}</span>
          </button>;
        })}
        <div className="registrationMode"><b>{inSetup?'Setup':system?.mode==='AUTO'?'Automatic':'Offline'}</b></div>
      </nav>

      <div className={`registrationBody view-${mobileView}`}>
        <div className="registrationMobileViews" role="tablist" aria-label="Registration workspace view"><button role="tab" aria-selected={mobileView==='images'} className={mobileView==='images'?'active':''} onClick={()=>setMobileView('images')}>Images</button><button role="tab" aria-selected={mobileView==='details'} className={mobileView==='details'?'active':''} onClick={()=>setMobileView('details')}>Results</button></div>
        <aside className="registrationSide">
          <div className="registrationControlRow" role="group" aria-label="Registration source">
            <button type="button" aria-pressed={mode==='images'} disabled={!!busy} onClick={()=>showSource('images')}>Images</button>
            <button type="button" aria-pressed={mode==='live'} disabled={!!busy} onClick={()=>showSource('live')}>Live cameras</button>
          </div>
          {mode==='images'?<>
            <div className="registrationFolderRow">
              <input value={folderPath} onChange={event=>setFolderPath(event.target.value)} disabled={!!busy}
                aria-label="Grid folder path" placeholder="Grid folder path" onKeyDown={event=>{if(event.key==='Enter'&&folderPath.trim())void loadFolder(folderPath)}}/>
              <button type="button" aria-label="Browse grid folders" title="Browse grid folders" disabled={!!busy} onClick={()=>void browseFolder()}><FolderOpen/></button>
              <button type="button" disabled={!!busy||!folderPath.trim()} onClick={()=>void loadFolder(folderPath)}>Load</button>
            </div>
            {folder&&<select className="registrationSelect" aria-label="Grid image set" value={source?.sampleId||''} disabled={!!busy}
              onChange={event=>selectFolderSet(folder,event.target.value)}>{folder.sets.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select>}
            <div className="registrationFileList">{CHANNELS.map(channel=><div className={`registrationFileRow ${files[channel.key]||source?'loaded':''}`} key={channel.key}>
              <span className="registrationChannelBadge">{channel.short}</span>
              <span className="registrationFileCopy"><b>{channel.label}</b>{files[channel.key]&&<small title={files[channel.key]?.name}>{files[channel.key]?.name}</small>}</span>
              <input ref={element=>{inputRefs.current[channel.key]=element}} type="file" accept=".bmp,.tif,.tiff,image/bmp,image/tiff"
                onChange={event=>{chooseFile(channel.key,event.target.files?.[0]);event.target.value=''}} aria-label={`Upload ${channel.label} image`} hidden/>
              <button className="registrationRowAction" disabled={!!busy} onClick={()=>inputRefs.current[channel.key]?.click()} title="Load image" aria-label={`Load ${channel.label} image`}><ImagePlus/></button>
              {files[channel.key]&&<button className="registrationRowAction remove" disabled={!!busy} onClick={()=>{
                resetSource();setFilesByHead(current=>{const next={...(current[head]||{})};delete next[channel.key];return {...current,[head]:next}});
              }} aria-label={`Remove ${channel.label} image`} title="Remove image"><X/></button>}
            </div>)}</div>
          </>:<div className="registrationLiveControls">
            <p>{connected?'Four cameras connected':`${headCameras.filter(item=>inventory?.connected[item.id]?.connected).length}/4 cameras connected`}</p>
            <div className="registrationControlRow">
              {hasServiceAccess(system?.session.role)&&!connected&&<button type="button" disabled={!!busy||!inSetup||headCameras.length!==4} onClick={()=>void connectHead()}><Camera/>Connect head</button>}
              <button type="button" disabled={!live.grabbing&&(!inSetup||!connected||live.snapping)} onClick={()=>live.grabbing?live.stop():void live.start()}>{live.grabbing?<Square/>:<Play/>}{live.grabbing?'Stop live':'Start live'}</button>
              {result&&<button type="button" disabled={!!busy||!inSetup||!connected} onClick={()=>void verifyLive()}>Verify live</button>}
            </div>
            {liveSet&&<small>Frame {new Date(liveSet.time).toLocaleTimeString()} · {liveSet.review}</small>}
            {!connected&&<small>Assign all four illuminations in Hardware, then connect this head in Setup.</small>}
          </div>}
          <label className="registrationMethod">Calibration method
            <select className="registrationSelect" value={method} disabled={!!busy} onChange={event=>setMethod(event.target.value as RegistrationMethod)}>
              <option value="optical">Optical correction</option><option value="global">Global geometry</option>
            </select>
          </label>
          <section className="registrationTransformSection">
            <div className="registrationSectionHead"><span><b>{liveVerification?'Live alignment error':'Alignment measurements'}</b></span>{result&&showResult&&<em>{result.method}</em>}</div>
            {result&&showResult?<div className="registrationTransformList">{CHANNELS.map(channel=>{
              const measurement=result.channels.find(item=>item.channel===channel.key);
              const verified=liveVerification?.measurements.find(item=>item.channel===channel.key);
              if(!measurement)return null;
              return <div key={channel.key} title={`${measurement.model} · X ${px(measurement.dx_px)} px · Y ${px(measurement.dy_px)} px · Rotation ${px(measurement.rotation_deg)}° · Scale X ${formatNumber(measurement.scale_x,5)} · Scale Y ${formatNumber(measurement.scale_y,5)} · 95th percentile ${px(measurement.held_out_p95_px)} px · Maximum ${px(measurement.held_out_max_px)} px`}>
                <b>{channel.short}</b><span>{channel.key==='h'?'Telecentric reference':verified?`${px(verified.rmse_px)} px RMSE`:`${px(measurement.before_rmse_px)} → ${px(measurement.held_out_rmse_px)} px RMSE`}</span>
                <small>{channel.key==='h'?`${result.width} × ${result.height} · ${liveVerification?new Date(liveVerification.captured_at).toLocaleTimeString():`${measurement.detected_boxes} boxes`}`:verified?`${verified.matched_boxes} matches · max ${px(verified.max_px)} px`:`${measurement.matched_boxes} matches · ${measurement.held_out_boxes} held out`}</small>
              </div>;
            })}</div>:<p className="registrationEmptyResult">Register the grid to measure alignment error.</p>}
          </section>
        </aside>

        <section className="registrationVisuals registrationLinkedVisuals" aria-label="Linked registration image previews">
          <div className="registrationReviewBar">
            <div className="registrationControlRow" role="group" aria-label="Alignment view" title="Overlay shows the telecentric reference in red and the aligned image in cyan.">
              {(['raw','aligned','overlay'] as const).map(item=><button key={item} type="button" aria-pressed={activeReview===item}
                disabled={item!=='raw'&&!canCompare} onClick={()=>{setReview(item);setFailed({});if(mode==='live'&&!live.grabbing)setNotice('Start live preview to apply the selected view.')}}>{item==='raw'?'Raw':item==='aligned'?'Aligned':'Overlay'}</button>)}
            </div>
            {shownReview==='overlay'&&<small className="registrationOverlayKey"><span>Red reference</span><span>Cyan aligned</span></small>}
            <div className="registrationControlRow" role="group" aria-label="Linked zoom">
              <button type="button" disabled={view.zoom<=1} aria-label="Zoom all images out" onClick={()=>setView(current=>zoomRegistration(current,1/1.25))}><Minus/></button>
              <output aria-label="Linked zoom level">{Math.round(view.zoom*100)}%</output>
              <button type="button" disabled={view.zoom>=8} aria-label="Zoom all images in" onClick={()=>setView(current=>zoomRegistration(current,1.25))}><Plus/></button>
              <button type="button" aria-label="Fit all images" title="Fit all images" onClick={()=>setView(FIT_VIEW)}><RotateCcw/></button>
            </div>
          </div>
          <input ref={batchInputRef} type="file" accept=".bmp,.tif,.tiff,image/bmp,image/tiff" multiple onChange={event=>{chooseCanvasFiles(event.target.files);event.target.value=''}} aria-label="Load one, three, or four registration images" hidden/>
          {CHANNELS.map((channel,index)=>{
            const url=imageUrl(channel.key),src=url&&failed[channel.key]!==url?url:undefined;
            const name=mode==='live'?liveSet?.time&&`${shownReview==='raw'?'Raw':shownReview==='overlay'?'Overlay':'Aligned'} camera frame`:files[channel.key]?.name||source?.name;
            return <article className={`registrationPreview ${src?'has-image':''}`} key={channel.key} data-illumination={channel.key}>
              <header onDoubleClick={()=>openImageWindow(src,channel.label)} onContextMenu={event=>{event.preventDefault();openImageWindow(src,channel.label)}} title="Double-click or right-click for image window">
                <span><i>{String(index+1).padStart(2,'0')}</i><b>{channel.label}</b></span>{channel.key==='h'&&<em>Reference</em>}
              </header>
              <RegistrationPreviewFrame src={src} view={view} onView={setView} label={channel.label}
                onError={()=>url&&setFailed(previous=>({...previous,[channel.key]:url}))}
                onPick={mode==='images'&&!busy?()=>{clickedChannelRef.current=channel.key;batchInputRef.current?.click()}:undefined}>
                <div className="registrationPreviewEmpty"><FileImage/>{url&&failed[channel.key]===url&&<b>Preview unavailable</b>}</div>
              </RegistrationPreviewFrame>
              <footer><span title={name}>{name||'—'}</span><div>
                {mode==='images'&&files[channel.key]&&<button onClick={()=>downloadLocalImage(files[channel.key]!)} title={`Download ${channel.label} source`} aria-label={`Download ${channel.label} source`}><Download/></button>}
              </div></footer>
            </article>;
          })}
        </section>
      </div>

      <footer className="registrationFooter">
        <div className="registrationNotice" role="status"><span className={busy?'processing':''}>{busy?<Loader2 className="spin"/>:<Camera/>}</span><p title={busy||notice}>{busy||notice}</p></div>
        <div className="registrationActions">
          {system?.mode==='AUTO'&&<button className="registrationSecondary" disabled={!!busy} onClick={()=>void switchToSetup()}>Switch to Setup</button>}
          {mode==='images'&&Object.keys(files).length>0&&<button className="registrationSecondary" disabled={!!busy}
            onClick={()=>void localImageArchive(files).then(blob=>downloadBlob(blob,`Registration_Head${head}_Originals.zip`)).catch(error=>setNotice(errorText(error)))} title="Save original images as ZIP"><Download/>Images</button>}
          {mode==='images'&&(source||Object.keys(files).length>0)&&<button className="registrationSecondary" disabled={!!busy} onClick={()=>{resetSource();setFolder(null);setFilesByHead(previous=>({...previous,[head]:{}}));setNotice('Images cleared.')}}><RotateCcw/>Clear</button>}
          <button className="registrationSecondary" disabled={!!busy||!inSetup||!canCompare} onClick={()=>void save('Outbox')}><Save/>Save to Outbox</button>
          {hasServiceAccess(system?.session.role)&&<button className="registrationSecondary" disabled={!!busy||!inSetup||!canCompare} onClick={()=>void save('Inbox')}>Direct Inbox</button>}
          <button className="registrationPrimary" disabled={!!busy||!ready||!inSetup} onClick={()=>void runRegistration()}><Camera/>{mode==='live'?'Register live grid':'Register'}</button>
        </div>
      </footer>
    </div>
    {folderOpen&&<BackendFolderPicker title="Choose calibration folder" folders={folderList} busy={folderBusy} error={folderError} onNavigate={path=>void browseFolder(path)}
      onSelect={path=>{setFolderPath(path);setFolderOpen(false);void loadFolder(path)}} onClose={()=>setFolderOpen(false)}/>}
  </div>;
}

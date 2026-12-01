'use client';

import {useCallback,useEffect,useRef,useState} from 'react';
import {Activity,Camera,ChevronDown,Crosshair,Download,FileImage,FolderOpen,ImagePlus,Loader2,Maximize2,MousePointer2,Play,RotateCcw,Save,SlidersHorizontal,Square,X,ZoomIn,ZoomOut} from 'lucide-react';
import {API,api,dataPackageUrl,previewUrl} from '@/lib/api';
import {createLocalImagePreview} from '@/lib/local-image-preview';
import {FOCUS_IMAGE_PATTERN as ACCEPTED,mapIlluminationImages} from '@/lib/illumination-images';
import {constrainImagePan} from '@/lib/image-pan';
import {localImageArchive} from '@/lib/lens-snapshot';
import {downloadBlob,openImageWindow} from '@/lib/image-window';
import {downloadPdfInsteadOfPreview} from '@/lib/desktop';
import {hardwareApi,type CameraAssignment,type CameraDevice,type CameraParameterChange,type CameraParameterKey,type CameraState,type FocusCameraInventory} from '@/lib/hardware';
import {CameraParameterEditor} from './CameraParameterEditor';
import {CameraLiveView} from './CameraLiveView';
import {useCameraGrab} from './useCameraGrab';
import type {Role,Sample,SystemInfo} from '@/types';

type Channel='h'|'p'|'d'|'n';
type TestTab='general'|'lens'|'focus-resolution'|'lighting';
type Tab='camera'|TestTab;
type Metric={key:string;label:string;value:number|null;status:'green'|'yellow'|'red'|'unavailable';optimum:[number,number];acceptable:[number,number];reason?:string};
type FocusResult={tab:TestTab;channel:Channel;metrics:Metric[];status:Metric['status'];note?:string};
type FocusLimit={key:string;label:string;min_role:Role;enabled?:boolean;acceptable_min:number;optimum_min:number;optimum_max:number;acceptable_max:number};
type FocusConfiguration={limits:FocusLimit[];channel_limits?:Partial<Record<Channel,FocusLimit[]>>;tabs?:Partial<Record<TestTab,string[]>>;valid?:boolean;validation_error?:string};
type CameraSlot={id:string;head:number;channel:string;display_name:string;mac_address:string;assigned:boolean;exposure_us:number;gain:number;black_level:number;led_channel:number;current_a:number;pulse_width_us:number;offset_x:number;offset_y:number;width:number;height:number;line_debouncer_time_us:number;reverse_x?:boolean};
type CameraConfig={head_count:number;cameras:CameraSlot[]};
type ImageView={zoom:number;offsetX:number;offsetY:number;crosshair:boolean;probe:boolean};
const DEFAULT_VIEW:ImageView={zoom:1,offsetX:0,offsetY:0,crosshair:true,probe:false};
const LIVE_PARAMETER_KEYS:readonly CameraParameterKey[]=['exposure_us','gain','black_level','width','height','offset_x','offset_y','line_debouncer_time_us','reverse_x'];
const CHANNELS=[
  {key:'h',name:'Telecentric Brightfield',short:'TBF'},
  {key:'p',name:'Phase Contrast',short:'PC'},
  {key:'d',name:'Dark Field',short:'DF'},
  {key:'n',name:'Diffuse Brightfield',short:'DBF'},
] as const;
const TABS:{key:Tab;label:string}[]=[
  {key:'camera',label:'Camera System'},
  {key:'general',label:'General'},
  {key:'lens',label:'Lens'},
  {key:'focus-resolution',label:'Focus + Resolution'},
  {key:'lighting',label:'Lighting'},
];
const EMPTY_FILES:Partial<Record<Channel,File>>={};
const FOCUS_ACCEPT='.bmp,.tif,.tiff,.png,image/bmp,image/tiff,image/png';
const SAVED_INPUTS={
  capture:[
    {key:'exposure_us',label:'Exposure',unit:'µs',min:28,max:10000000},
    {key:'gain',label:'Gain',min:0,max:490},
    {key:'black_level',label:'Black level',min:0,max:600},
  ],
  sensor:[
    {key:'width',label:'Width',unit:'px',min:1,max:2456},
    {key:'height',label:'Height',unit:'px',min:1,max:2058},
    {key:'offset_x',label:'Offset X',unit:'px',min:0,max:2455},
    {key:'offset_y',label:'Offset Y',unit:'px',min:0,max:2057},
    {key:'line_debouncer_time_us',label:'Debounce',unit:'µs',min:0,max:100},
  ],
  lighting:[
    {key:'led_channel',label:'LED channel',min:1,max:16},
    {key:'pulse_width_us',label:'Pulse width',unit:'µs',min:0,max:200000},
    {key:'current_a',label:'LED current',unit:'A',min:0,max:4,step:.01},
  ],
} as const;
type InputGroup='live'|'assignment'|keyof typeof SAVED_INPUTS;
export type FocusLensSource={datasetId:string;sample:Sample};
type UploadedFocus={head:number;datasetId:string;sampleId:string};
const ROLE_RANK:Record<Role,number>={NoUser:0,Operator:1,Tester:1,Service:2,Administrator:3,Superuser:4};
const EXPECTED_METRICS:Record<TestTab,{key:string;label:string;minRole?:Role}[]>={
  general:[{key:'brightness',label:'Brightness'},{key:'contrast',label:'Contrast'}],
  lens:[{key:'brightness',label:'Brightness'},{key:'outer_circle_concentricity',label:'Edge continuity'},{key:'outer_circle_diameter',label:'Outer diameter'},{key:'outer_ring_roundness',label:'Edge roundness',minRole:'Service'},{key:'focus_score',label:'Sharpness'}],
  'focus-resolution':[{key:'middle_circle_resolution',label:'Middle circle resolution'},{key:'vertical_cross_position',label:'Vertical cross position'},{key:'horizontal_cross_position',label:'Horizontal cross position'},{key:'focus_jig_center',label:'Focus jig centre'},{key:'focus_score',label:'Focus score'}],
  lighting:[{key:'brightness',label:'Brightness'},{key:'halo_concentricity',label:'Halo concentricity',minRole:'Administrator'},{key:'outer_circle_concentricity',label:'Outer circle concentricity'},{key:'outer_circle_diameter',label:'Outer circle diameter'}],
};
function visibleMetrics(tab:TestTab,role:Role,config?:FocusConfiguration|null,channel?:Channel){
  if(!config)return EXPECTED_METRICS[tab].filter(metric=>ROLE_RANK[role]>=ROLE_RANK[metric.minRole||'NoUser']);
  const limits=new Map(config.limits.map(item=>[item.key,item]));
  if(channel)for(const item of config.channel_limits?.[channel]||[])limits.set(item.key,item);
  const keys=config.tabs?.[tab]||EXPECTED_METRICS[tab].map(item=>item.key);
  return keys.flatMap(key=>{const item=limits.get(key);return item&&item.enabled!==false&&ROLE_RANK[role]>=ROLE_RANK[item.min_role||'NoUser']?[{key:item.key,label:item.label,minRole:item.min_role}]:[]});
}

export function FocusWorkspace({onClose,initialLens}:{onClose:()=>void;initialLens?:FocusLensSource}){
  const[tab,setTab]=useState<Tab>(initialLens?'lens':'camera');
  const[head,setHead]=useState(1);
  const[activeChannel,setActiveChannel]=useState<Channel>('h');
  const[inputChannel,setInputChannel]=useState<Channel|null>(null);
  const[inputGroup,setInputGroup]=useState<InputGroup>('assignment');
  const[filesByHead,setFilesByHead]=useState<Record<number,Partial<Record<Channel,File>>>>({});
  const[results,setResults]=useState<Record<string,FocusResult>>({});
  const[uploadedByHead,setUploadedByHead]=useState<Record<number,UploadedFocus>>({});
  const[previews,setPreviews]=useState<Partial<Record<Channel,string>>>({});
  const[failedPreviews,setFailedPreviews]=useState<Partial<Record<Channel,boolean>>>({});
  const[imageSizes,setImageSizes]=useState<Partial<Record<string,{src:string;width:number;height:number}>>>({});
  const[views,setViews]=useState<Record<string,ImageView>>({});
  const[system,setSystem]=useState<SystemInfo|null>(null);
  const[cameraConfig,setCameraConfig]=useState<CameraConfig|null>(null);
  const[focusConfig,setFocusConfig]=useState<FocusConfiguration|null>(null);
  const[limitsOpen,setLimitsOpen]=useState(false);
  const[inventory,setInventory]=useState<FocusCameraInventory|null>(null);
  const[devices,setDevices]=useState<CameraDevice[]>([]);
  const[liveScope,setLiveScope]=useState<'head'|'camera'>('head');
  const[tuningCamera,setTuningCamera]=useState<CameraAssignment|null>(null);
  const[reference,setReference]=useState<Record<string,FocusResult>>({});
  const[busy,setBusy]=useState(false);
  const pendingProfiles=useRef(new Set<string>());
  const pendingParameters=useRef(new Map<string,Set<CameraParameterKey>>());
  const requestedLiveFrame=useRef(false);
  const[notice,setNotice]=useState('Load images, open a lens snapshot ZIP, or snap a connected head.');
  const inputRefs=useRef<Partial<Record<Channel,HTMLInputElement|null>>>({});
  const batchInputRef=useRef<HTMLInputElement|null>(null);
  const snapshotInputRef=useRef<HTMLInputElement|null>(null);
  const filesMenu=useRef<HTMLDetailsElement>(null);
  const inputGroupRef=useRef<HTMLSelectElement>(null);
  const inputOpener=useRef<HTMLButtonElement|null>(null);
  const clickedChannelRef=useRef<Channel>('h');
  const suppressCanvasClickRef=useRef(false);
  const dragRef=useRef<{key:string;x:number;y:number;offsetX:number;offsetY:number;moved:boolean}|null>(null);
  const pixelsRef=useRef<Record<string,{pixels:Uint8ClampedArray;width:number;height:number}>>({});
  const probeRefs=useRef<Record<string,HTMLSpanElement|null>>({});
  const stageRefs=useRef<Partial<Record<string,HTMLDivElement|null>>>({});
  const files=filesByHead[head]||EMPTY_FILES;
  const uploaded=uploadedByHead[head]||null;
  const count=CHANNELS.filter(channel=>files[channel.key]).length;
  const testTab:TestTab=tab==='camera'?'general':tab;
  const hasResults=CHANNELS.some(channel=>!!results[`${head}:${testTab}:${channel.key}`]);
  const role=system?.session.role||'NoUser';
  const headCameras=inventory?.config?.cameras.filter(item=>item.enabled&&item.head===head)||[];
  const selectedCamera=headCameras.find(item=>item.channel===activeChannel);
  const readyCameras=headCameras.filter(item=>inventory?.connected[item.id]?.connected);
  const canTune=system?.mode==='SETUP'&&ROLE_RANK[role]>=ROLE_RANK.Service;
  const canEditProfile=system?.mode==='SETUP'&&ROLE_RANK[role]>=ROLE_RANK.Operator;
  const liveReady=system?.mode==='SETUP'&&(liveScope==='head'?readyCameras.length===4:!!selectedCamera&&readyCameras.includes(selectedCamera));
  const live=useCameraGrab(captureLive,error=>setNotice(error.message));
  const liveBusy=live.grabbing||live.snapping||live.changing;
  const tuningConnection=tuningCamera?inventory?.connected[tuningCamera.id]:undefined;
  const inputCamera=inputChannel&&cameraConfig?.cameras.find(item=>item.head===head&&(item.channel==='f'?'n':item.channel)===inputChannel);
  const inputAssignment=headCameras.find(item=>item.channel===inputChannel);
  const inputConnection=inputAssignment?inventory?.connected[inputAssignment.id]:undefined;
  const inputName=CHANNELS.find(item=>item.key===inputChannel)?.name;
  const profileReadOnly=busy||liveBusy||!canEditProfile;
  const liveProfileReadOnly=busy||live.changing||!canEditProfile;
  const headCount=Math.max(cameraConfig?.head_count||1,...(inventory?.config.cameras.map(item=>item.head)||[]));

  function closeInputs(restoreFocus=false){
    setInputChannel(null);
    if(restoreFocus)inputOpener.current?.focus();
  }

  function openInputs(channel:Channel,opener:HTMLButtonElement){
    if(inputChannel===channel){closeInputs();return}
    inputOpener.current=opener;
    setInputChannel(channel);
    setInputGroup(readyCameras.some(camera=>camera.channel===channel)?'live':'assignment');
  }

  useEffect(()=>{if(inputChannel)inputGroupRef.current?.focus()},[inputChannel]);

  const constrainView=useCallback((key:string,next:ImageView):ImageView=>{
    const stage=stageRefs.current[key],image=stage?.querySelector('img');
    if(!stage||!image?.naturalWidth||!image.naturalHeight)return next;
    const rect=stage.getBoundingClientRect();
    if(rect.width<=0||rect.height<=0)return next;
    const fit=Math.min(rect.width/image.naturalWidth,rect.height/image.naturalHeight);
    const width=image.naturalWidth*fit*next.zoom,height=image.naturalHeight*fit*next.zoom;
    const left=(rect.width-width)/2,top=(rect.height-height)/2;
    const bounded=constrainImagePan(rect,{x:left+next.offsetX,y:top+next.offsetY,width,height});
    return {...next,offsetX:bounded.x-left,offsetY:bounded.y-top};
  },[]);

  useEffect(()=>{
    let frame=0;
    const align=()=>setViews(current=>{
      let next=current;
      for(const channel of CHANNELS){
        const key=`${head}:${channel.key}`,view=current[key]||DEFAULT_VIEW,bounded=constrainView(key,view);
        if(view.offsetX!==bounded.offsetX||view.offsetY!==bounded.offsetY)next={...next,[key]:bounded};
      }
      return next;
    });
    const observer=new ResizeObserver(()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(align)});
    for(const channel of CHANNELS){const stage=stageRefs.current[`${head}:${channel.key}`];if(stage)observer.observe(stage)}
    align();
    return()=>{cancelAnimationFrame(frame);observer.disconnect()};
  },[head,tab,activeChannel,imageSizes,constrainView]);

  useEffect(()=>{
    const body=document.body.style.overflow;
    const root=document.documentElement.style.overflow;
    document.body.style.overflow='hidden';
    document.documentElement.style.overflow='hidden';
    let active=true;
    void Promise.allSettled([api.system(),api.getCameraSystem(),api.getFocusConfig(),hardwareApi.focusCameras()]).then(([systemResult,cameraResult,focusResult,hardwareResult])=>{
      if(!active)return;
      if(systemResult.status==='fulfilled')setSystem(systemResult.value);
      if(hardwareResult.status==='fulfilled'&&hardwareResult.value.config)setInventory(hardwareResult.value);
      if(cameraResult.status==='fulfilled'&&Array.isArray(cameraResult.value?.cameras))setCameraConfig(cameraResult.value as CameraConfig);
      if(focusResult.status==='fulfilled'&&Array.isArray(focusResult.value?.limits)){
        setFocusConfig(focusResult.value as FocusConfiguration);
        if(focusResult.value.valid===false)setNotice(focusResult.value.validation_error||'Invalid focus evaluation limits.');
      }
    });
    return()=>{active=false;document.body.style.overflow=body;document.documentElement.style.overflow=root};
  },[]);
  useEffect(()=>{if(!liveReady)live.stop()},[liveReady]);
  useEffect(()=>{
    if(requestedLiveFrame.current&&liveReady&&!busy){requestedLiveFrame.current=false;void live.snap()}
  },[liveReady,busy]);

  // Debounce typing; serialize writes behind an accepted frame, then refresh.
  // Stored images are never artificially altered to imitate camera settings.
  useEffect(()=>{
    if(tab!=='camera'||!canTune||busy||!cameraConfig)return;
    const pending=cameraConfig.cameras.filter(profile=>profile.head===head&&pendingProfiles.current.has(profile.id)&&headCameras.some(camera=>camera.channel===(profile.channel==='f'?'n':profile.channel)&&inventory?.connected[camera.id]?.connected));
    if(!pending.length)return;
    const timer=window.setTimeout(()=>void live.change(async()=>{
      for(const profile of pending){
        const assignment=headCameras.find(camera=>camera.channel===(profile.channel==='f'?'n':profile.channel));
        if(assignment){await applyProfile(profile,assignment);await captureLive(assignment)}
      }
      setNotice('Camera settings applied. Live image refreshed.');
    }),500);
    return()=>window.clearTimeout(timer);
  },[cameraConfig,inventory,head,tab,canTune,busy]);

  useEffect(()=>()=>{Object.values(previews).forEach(url=>URL.revokeObjectURL(url))},[previews]);
  useEffect(()=>{
    if(uploaded){setPreviews({});setFailedPreviews({});return}
    const controller=new AbortController();
    void Promise.all(CHANNELS.map(async ({key})=>{
      const file=files[key];
      if(!file)return {key};
      try{return {key,url:await createLocalImagePreview(file,controller.signal)}}
      catch(error){return {key,error}}
    })).then(next=>{
      if(controller.signal.aborted){for(const item of next)if(item.url)URL.revokeObjectURL(item.url);return}
      setPreviews(Object.fromEntries(next.flatMap(item=>item.url?[[item.key,item.url]]:[])));
      setFailedPreviews(Object.fromEntries(next.flatMap(item=>item.error?[[item.key,true]]:[])));
      const failure=next.find(item=>item.error)?.error;
      if(failure)setNotice(failure instanceof Error?failure.message:'Could not load this image.');
    });
    return()=>controller.abort();
  },[head,files,uploaded]);

  function chooseFile(channel:Channel,file?:File){
    if(!file||busy||liveBusy)return;
    if(!ACCEPTED.test(file.name)){setNotice('Use BMP, TIFF or PNG images.');return}
    setFilesByHead(current=>({...current,[head]:{...(current[head]||{}),[channel]:file}}));
    const viewKey=`${head}:${channel}`;
    setViews(current=>({...current,[viewKey]:DEFAULT_VIEW}));
    delete pixelsRef.current[viewKey];
    setUploadedByHead(current=>{const next={...current};delete next[head];return next});
    setResults(current=>Object.fromEntries(Object.entries(current).filter(([key])=>!key.startsWith(`${head}:`))));
    setNotice(`${CHANNELS.find(item=>item.key===channel)?.name} image loaded.`);
  }

  function openCanvasPicker(channel:Channel){
    if(busy||liveBusy)return;
    clickedChannelRef.current=channel;
    batchInputRef.current?.click();
  }

  const replaceImages=useCallback((headIndex:number,mapped:Partial<Record<Channel,File>>,source?:UploadedFocus)=>{
    // Replace the head's complete set so a missing fourth image cannot come
    // from the previous lens. Results and image coordinates belong to that set.
    setFilesByHead(current=>({...current,[headIndex]:mapped}));
    setViews(current=>Object.fromEntries(Object.entries(current).filter(([key])=>!key.startsWith(`${headIndex}:`))));
    for(const channel of CHANNELS)delete pixelsRef.current[`${headIndex}:${channel.key}`];
    dragRef.current=null;
    setUploadedByHead(current=>{const next={...current};if(source)next[headIndex]=source;else delete next[headIndex];return next});
    setResults(current=>Object.fromEntries(Object.entries(current).filter(([key])=>!key.startsWith(`${headIndex}:`))));
    setActiveChannel(current=>mapped[current]?current:CHANNELS.find(channel=>mapped[channel.key])?.key||'h');
  },[]);

  function chooseCanvasFiles(selected:FileList|null){
    if(!selected?.length||busy||liveBusy)return;
    const chosen=Array.from(selected);
    if(chosen.length===1){
      chooseFile(clickedChannelRef.current,chosen[0]);
      return;
    }
    const mapping=mapIlluminationImages(chosen,true);
    if(!mapping.ok){setNotice(mapping.message);return}
    replaceImages(head,mapping.images);
    setNotice(`${chosen.length} illumination images loaded. Ready for focus checks.`);
  }

  const loadLens=useCallback(async ({datasetId,sample}:FocusLensSource,headIndex:number,signal?:AbortSignal)=>{
    const channels=CHANNELS.filter(channel=>sample.images[channel.key]);
    if(!channels.length)throw new Error('This lens has no supported illumination images.');
    const images=await Promise.all(channels.map(async ({key})=>{
      const response=await fetch(`${API}/datasets/${encodeURIComponent(datasetId)}/image/${encodeURIComponent(sample.id)}/${key}`,{signal});
      if(!response.ok)throw new Error(`Could not load the ${key.toUpperCase()} lens image.`);
      return [key,new File([await response.blob()],sample.images[key].filename)] as const;
    }));
    if(signal?.aborted)return;
    replaceImages(headIndex,Object.fromEntries(images),{head:headIndex,datasetId,sampleId:sample.id});
    setTab('lens');
    setNotice(`Lens snapshot loaded with ${channels.length} illumination image(s).`);
  },[replaceImages]);

  useEffect(()=>{
    if(!initialLens)return;
    const controller=new AbortController();
    const cameraHead=Number(/^Head (\d+)$/i.exec(initialLens.sample.metadata?.machine||'')?.[1])||1;
    setHead(cameraHead);
    setBusy(true);
    void loadLens(initialLens,cameraHead,controller.signal)
      .catch(error=>{if(!controller.signal.aborted)setNotice((error as Error).message)})
      .finally(()=>{if(!controller.signal.aborted)setBusy(false)});
    return()=>controller.abort();
  },[initialLens,loadLens]);

  async function importSnapshot(file?:File){
    if(!file||busy||liveBusy)return;
    setBusy(true);
    setNotice('Opening lens snapshot…');
    try{
      const dataset=await api.importFocusSnapshot(file,head);
      if(!dataset.samples[0])throw new Error('The snapshot has no readable lens images.');
      await loadLens({datasetId:dataset.id,sample:dataset.samples[0]},head);
    }catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function captureLive(cameraOverride?:CameraAssignment){
    if(cameraOverride?!inventory?.connected[cameraOverride.id]?.connected:!liveReady)return;
    const singleCamera=!!cameraOverride||liveScope==='camera';
    const cameraInput=cameraOverride||selectedCamera;
    if(focusConfig?.valid===false&&tab!=='camera')throw new Error(focusConfig.validation_error||'Correct the evaluation limits before running this check.');
    for(const camera of headCameras.filter(item=>!singleCamera||item.id===cameraInput?.id)){
      const profile=cameraConfig?.cameras.find(item=>item.head===head&&(item.channel==='f'?'n':item.channel)===camera.channel);
      if(profile&&pendingProfiles.current.has(profile.id))await applyProfile(profile,camera);
    }
    const capture=await hardwareApi.focusFrame(head,testTab,singleCamera?cameraInput?.id:undefined);
    const images=await Promise.all(capture.frames.map(async frame=>{
      const response=await fetch(hardwareApi.previewUrl(frame),{signal:AbortSignal.timeout(20000)});
      if(!response.ok)throw new Error(`Could not load the ${frame.channel.toUpperCase()} capture.`);
      return [frame.channel,new File([await response.blob()],`FocusHead${head}.${frame.channel}.png`)] as const;
    }));
    setFilesByHead(current=>({...current,[head]:!singleCamera?Object.fromEntries(images):{...current[head],...Object.fromEntries(images)}}));
    setUploadedByHead(current=>{if(!current[head])return current;const next={...current};delete next[head];return next});
    const values=Object.fromEntries(capture.results.map(value=>[`${head}:${testTab}:${value.channel}`,value]));
    const capturedChannels=new Set(capture.frames.map(frame=>frame.channel));
    setResults(current=>({...Object.fromEntries(Object.entries(current).filter(([key])=>!key.startsWith(`${head}:`)||!capturedChannels.has(key.split(':')[2] as Channel))),...values}));
    setReference(current=>({...values,...current}));
    setNotice(!singleCamera?'Fresh four-camera frame evaluated.':'Fresh camera frame evaluated.');
  }

  async function connectForFocus(){
    if(!canTune||busy||liveBusy)return;
    setBusy(true);
    try{
      if(liveScope==='head')await hardwareApi.connectHead(head);
      else if(selectedCamera)await hardwareApi.connect(selectedCamera.id);
      const connected=await hardwareApi.focusCameras();
      setInventory(connected);
      for(const [id,state] of Object.entries(connected.connected))updateConnection(id,state);
      setNotice('Camera input ready. Use Snap or Grab.');
    }catch(error){requestedLiveFrame.current=false;setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function loadLiveFrame(){
    if(busy||liveBusy)return;
    if(liveReady){await live.snap();return}
    requestedLiveFrame.current=true;
    await connectForFocus();
  }

  async function disconnectFocus(){
    if(!canTune||busy||liveBusy)return;
    setBusy(true);
    try{
      if(liveScope==='head')await hardwareApi.disconnectHead(head);
      else if(selectedCamera)await hardwareApi.disconnect(selectedCamera.id);
      setInventory(await hardwareApi.focusCameras());
      setNotice('Camera connection released.');
    }catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function discoverFocusCameras(){
    if(!canTune||busy||liveBusy)return;
    setBusy(true);
    try{
      const result=await hardwareApi.discover();
      setDevices(result.devices);
      setNotice(`${result.devices.length} cameras discovered.`);
    }catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function assignLiveCamera(channel:Channel,serial:string){
    if(!canTune||busy||liveBusy||!inventory||!serial)return;
    if(Object.values(inventory.connected).some(camera=>camera.connected)){
      setNotice('Disconnect the cameras before changing an assignment.');
      return;
    }
    const existing=inventory.config.cameras.find(item=>item.head===head&&item.channel===channel);
    const assignment={
      id:existing?.id||`camera-${crypto.randomUUID().slice(0,8)}`,
      name:existing?.name||CHANNELS.find(item=>item.key===channel)!.name,
      head,channel,serial,enabled:true,
    };
    setBusy(true);
    try{
      const {config}=await hardwareApi.inventory();
      const cameras=[...config.cameras.filter(item=>item.id!==assignment.id),assignment];
      setInventory(await hardwareApi.save({...config,cameras}));
      setNotice('Camera assignment saved. Connect it to preview and tune the live image.');
    }catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  function updateConnection(id:string,value:CameraState){
    setInventory(current=>current?{...current,connected:{...current.connected,[id]:value}}:current);
    const assignment=headCameras.find(camera=>camera.id===id);
    if(!assignment||!value.connected)return;
    setCameraConfig(current=>current?{...current,cameras:current.cameras.map(profile=>{
      if(profile.head!==assignment.head||(profile.channel==='f'?'n':profile.channel)!==assignment.channel)return profile;
      const next={...profile};
      for(const key of LIVE_PARAMETER_KEYS){
        if(pendingParameters.current.get(profile.id)?.has(key))continue;
        const feature=value.parameters?.[key]||(key==='exposure_us'||key==='gain'?value[key]:undefined);
        const actual=feature?.value??(key==='width'||key==='height'?value[key]:undefined);
        if(actual==null||!Number.isFinite(Number(actual)))continue;
        if(key==='reverse_x')next.reverse_x=Boolean(Number(actual));
        else next[key]=Number(actual);
      }
      return next;
    })}:current);
  }

  function changeView(key:string,patch:Partial<ImageView>){
    setViews(current=>({...current,[key]:constrainView(key,{...(current[key]||DEFAULT_VIEW),...patch})}));
  }

  function cacheImagePixels(key:string,image:HTMLImageElement){
    setImageSizes(current=>({...current,[key]:{src:image.getAttribute('src')||image.src,width:image.naturalWidth,height:image.naturalHeight}}));
    try{
      const canvas=document.createElement('canvas');
      const scale=Math.min(1,512/Math.max(image.naturalWidth,image.naturalHeight));
      canvas.width=Math.max(1,Math.round(image.naturalWidth*scale));
      canvas.height=Math.max(1,Math.round(image.naturalHeight*scale));
      const context=canvas.getContext('2d',{willReadFrequently:true});if(!context)return;
      context.drawImage(image,0,0,canvas.width,canvas.height);
      pixelsRef.current[key]={pixels:context.getImageData(0,0,canvas.width,canvas.height).data,width:canvas.width,height:canvas.height};
    }catch{delete pixelsRef.current[key]}
  }

  function updateProbe(key:string,event:React.PointerEvent<HTMLDivElement>){
    const image=event.currentTarget.querySelector('img');
    const label=probeRefs.current[key];
    if(!image||!label)return;
    const rect=image.getBoundingClientRect();
    const fit=Math.min(rect.width/image.naturalWidth,rect.height/image.naturalHeight);
    const width=image.naturalWidth*fit;
    const height=image.naturalHeight*fit;
    const x=Math.floor((event.clientX-rect.left-(rect.width-width)/2)/fit);
    const y=Math.floor((event.clientY-rect.top-(rect.height-height)/2)/fit);
    if(x<0||x>=image.naturalWidth||y<0||y>=image.naturalHeight){label.textContent='X — · Y — · Gray —';return}
    const cached=pixelsRef.current[key];
    let gray='—';
    if(cached){
      const px=Math.min(cached.width-1,Math.floor(x*cached.width/image.naturalWidth));
      const py=Math.min(cached.height-1,Math.floor(y*cached.height/image.naturalHeight));
      const offset=(py*cached.width+px)*4;
      gray=String(Math.round(cached.pixels[offset]*.2126+cached.pixels[offset+1]*.7152+cached.pixels[offset+2]*.0722));
    }
    label.textContent=`X ${x} · Y ${y} · Gray ${gray}`;
  }

  async function evaluate(){
    if(tab==='camera'||count===0||busy||liveBusy)return;
    setBusy(true);setNotice('Uploading images and calculating focus values…');
    try{
      const source=await ensureUploaded();
      const evaluated=await Promise.all(CHANNELS.filter(channel=>files[channel.key]).map(async channel=>{
        const value=await api.focus(source.datasetId,source.sampleId,channel.key,tab) as FocusResult;
        return [`${head}:${tab}:${channel.key}`,value] as const;
      }));
      setResults(current=>({...current,...Object.fromEntries(evaluated)}));
      setNotice(`${TABS.find(item=>item.key===tab)?.label} offline estimate complete for Head ${head}.`);
    }catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function saveImages(){
    try{downloadBlob(await localImageArchive(files),`Focus_Head${head}_Originals.zip`);setNotice('Original images saved in one ZIP.')}
    catch(error){setNotice((error as Error).message)}
  }

  function updateCamera(id:string,key:keyof CameraSlot,value:string){
    if(!cameraConfig)return;
    if(LIVE_PARAMETER_KEYS.includes(key as CameraParameterKey)){
      pendingProfiles.current.add(id);
      const keys=new Set(pendingParameters.current.get(id));keys.add(key as CameraParameterKey);pendingParameters.current.set(id,keys);
    }
    setCameraConfig({...cameraConfig,cameras:cameraConfig.cameras.map(item=>item.id===id?{...item,[key]:key==='mac_address'?value:key==='reverse_x'?value==='true':Number(value)}:item)});
  }

  function addCamera(channel:Channel){
    if(!cameraConfig)return;
    const name=CHANNELS.find(item=>item.key===channel)?.name||channel.toUpperCase();
    const slot:CameraSlot={id:`cam-${head}-${channel}`,head,channel,display_name:name,mac_address:'UNASSIGNED',assigned:false,exposure_us:60,gain:0,black_level:0,led_channel:CHANNELS.findIndex(item=>item.key===channel)+1,current_a:0.45,pulse_width_us:100,offset_x:0,offset_y:0,width:2448,height:2048,line_debouncer_time_us:0};
    setCameraConfig({...cameraConfig,head_count:Math.max(cameraConfig.head_count,head),cameras:[...cameraConfig.cameras,slot]});
    setNotice(`${name} slot added. Enter its MAC address, then save to Outbox.`);
  }

  async function saveCamera(){
    if(!cameraConfig||busy)return;
    setBusy(true);
    try{validateProfiles();setCameraConfig(await api.saveCameraSystem(cameraConfig) as CameraConfig);setNotice(`Head ${head} settings saved to Outbox. Camera changes apply before the next capture.`)}
    catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  function validateProfiles(){
    for(const camera of cameraConfig?.cameras.filter(item=>item.head===head)||[]){
      for(const group of Object.values(SAVED_INPUTS))for(const field of group){
        const value=camera[field.key];
        if(!Number.isFinite(value)||value<field.min||value>field.max)throw new Error(`${camera.display_name}: ${field.label} must be between ${field.min} and ${field.max}.`);
      }
    }
  }

  async function applyProfile(profile:CameraSlot,assignment:CameraAssignment){
    if(!canTune)throw new Error('Service or Administrator access in Setup is required to apply camera parameters.');
    const connection=inventory?.connected[assignment.id];
    if(!connection?.connected)throw new Error('Connect this camera before applying its parameters.');
    const changes:CameraParameterChange={};
    const keys=pendingParameters.current.get(profile.id)||new Set<CameraParameterKey>();
    for(const key of keys){
      const feature=connection.parameters?.[key]||(key==='exposure_us'||key==='gain'?connection[key]:undefined);
      const value=key==='reverse_x'?!!profile.reverse_x:profile[key];
      if(!feature?.writable)throw new Error(`${profile.display_name}: ${key.replaceAll('_',' ')} is not writable on this camera.`);
      if(Number(feature.value)===Number(value))continue;
      if(!Number.isFinite(Number(value))||Number(value)<feature.min||Number(value)>feature.max)throw new Error(`${profile.display_name}: ${key.replaceAll('_',' ')} is outside the connected camera range ${feature.min}–${feature.max}.`);
      if(key==='reverse_x')changes.reverse_x=Boolean(value);
      else changes[key]=Number(value);
    }
    const updated=Object.keys(changes).length?await hardwareApi.configure(assignment.id,changes):null;
    if(pendingParameters.current.get(profile.id)===keys){pendingProfiles.current.delete(profile.id);pendingParameters.current.delete(profile.id)}
    if(updated)updateConnection(assignment.id,updated);
  }

  async function ensureUploaded():Promise<UploadedFocus>{
    if(uploaded?.head===head)return uploaded;
    const batch=await api.uploadFocusImages(files,head);
    const sample=batch.samples?.[0];
    if(!sample)throw new Error('No camera sample was created from these images.');
    const source={head,datasetId:batch.id,sampleId:sample.id};
    setUploadedByHead(current=>({...current,[head]:source}));
    return source;
  }

  async function assignCamera(id:string){
    if(!cameraConfig||busy)return;
    const next={...cameraConfig,cameras:cameraConfig.cameras.map(item=>item.id===id?{...item,assigned:true}:item)};
    setBusy(true);
    try{setCameraConfig(await api.saveCameraSystem(next) as CameraConfig);setNotice('Camera assignment saved to Outbox.')}
    catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function switchToSetup(){
    if(busy)return;
    setBusy(true);
    try{await api.setMode('SETUP');setSystem(await api.system());setNotice('Setup mode ready for camera settings.')}
    catch(error){setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  async function saveValues(){
    if(count){
      setBusy(true);
      try{
        const source=await ensureUploaded();
        const texts=await Promise.all(CHANNELS.filter(channel=>files[channel.key]).map(async channel=>{
          const response=await fetch(`${API}/setup/focus/save-values?camera_head=${head}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dataset_id:source.datasetId,sample_id:source.sampleId,channel:channel.key,tab:testTab})});
          if(!response.ok)throw new Error(`Values export failed (HTTP ${response.status}).`);
          return `${channel.name}\n${await response.text()}`;
        }));
        downloadBlob(new Blob([texts.join('\n\n')],{type:'text/plain'}),`${new Date().toISOString().replace(/[:.]/g,'-')}_Head${head}_Inbox.txt`);
        setNotice('All configured values exported, including checks hidden by the display role.');
      }catch(error){setNotice((error as Error).message)}
      finally{setBusy(false)}
      return;
    }
    const lines=[`Focus Check | Head ${head} | ${TABS.find(item=>item.key===tab)?.label}`,`Created: ${new Date().toISOString()}`,''];
    for(const channel of CHANNELS){
      const value=results[`${head}:${testTab}:${channel.key}`];
      lines.push(`${channel.name}: ${value?.status.toUpperCase()||'N/A'}`);
      for(const expected of visibleMetrics(testTab,role,focusConfig,channel.key)){
        const metric=value?.metrics.find(item=>item.key===expected.key);
        lines.push(metric?`  ${metric.label}: ${metric.value??'n/a'} (${metric.status}) | optimum ${metric.optimum.join('–')} | acceptable ${metric.acceptable.join('–')}${metric.reason?` | ${metric.reason}`:''}`:`  ${expected.label}: n/a`);
      }
      for(const metric of value?.metrics.filter(item=>!EXPECTED_METRICS[testTab].some(expected=>expected.key===item.key))||[]){
        lines.push(`  ${metric.label}: ${metric.value??'n/a'} (${metric.status}) | optimum ${metric.optimum.join('–')} | acceptable ${metric.acceptable.join('–')}`);
      }
      lines.push('');
    }
    const url=URL.createObjectURL(new Blob([lines.join('\n')],{type:'text/plain'}));
    const link=document.createElement('a');link.href=url;link.download=`${new Date().toISOString().replace(/[:.]/g,'-')}_Head${head}_Inbox.txt`;link.click();
    window.setTimeout(()=>URL.revokeObjectURL(url),1000);
    setNotice('Focus values exported.');
  }

  async function savePackage(){
    if(!count||busy||liveBusy)return;
    const downloadReport=downloadPdfInsteadOfPreview();
    const reportWindow=downloadReport?null:window.open('about:blank','_blank');
    if(reportWindow){reportWindow.opener=null;reportWindow.document.title='Focus report';reportWindow.document.body.textContent='Preparing focus report…'}
    setBusy(true);
    try{
      const source=await ensureUploaded();
      const init={method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dataset_id:source.datasetId,sample_id:source.sampleId,camera_head:head})};
      const response=await fetch(dataPackageUrl(),init);
      if(!response.ok)throw new Error(`Data package failed (HTTP ${response.status}).`);
      downloadBlob(await response.blob(),`Focus_Head${head}_DataPackage.zip`);
      setNotice('Data package downloaded. The PDF report is also included in the ZIP.');
      if(reportWindow||downloadReport){
        try{
          const report=await fetch(`${dataPackageUrl()}?report=pdf`,init);
          if(!report.ok)throw new Error(`Report preview failed (HTTP ${report.status}).`);
          const blob=await report.blob();
          if(downloadReport)downloadBlob(blob,`Focus_Head${head}_Report.pdf`);
          else if(reportWindow){const url=URL.createObjectURL(blob);reportWindow.location.replace(url);window.setTimeout(()=>URL.revokeObjectURL(url),300000)}
        }catch(error){reportWindow?.close();setNotice(`ZIP saved. ${(error as Error).message} Open report.pdf inside the ZIP.`)}
      }
    }catch(error){reportWindow?.close();setNotice((error as Error).message)}
    finally{setBusy(false)}
  }

  return <div className="focusModal" role="dialog" aria-modal="true" aria-label="Focus Check" onPointerDown={event=>{if(event.target===event.currentTarget)onClose()}}>
    <div className="focusWindow focusWorkbench" data-section={tab}>
      <input ref={batchInputRef} type="file" accept={FOCUS_ACCEPT} multiple hidden aria-label="Load one to four focus images" onChange={event=>{chooseCanvasFiles(event.target.files);event.target.value=''}}/>
      <input ref={snapshotInputRef} type="file" accept=".zip,application/zip" hidden aria-label="Open lens snapshot ZIP" onChange={event=>{void importSnapshot(event.target.files?.[0]);event.target.value=''}}/>
      <datalist id="focus-known-macs">{Array.from(new Set(cameraConfig?.cameras.map(item=>item.mac_address).filter(value=>value&&value!=='UNASSIGNED')||[])).map(value=><option key={value} value={value}/>)}</datalist>
      <header className="focusHeader">
        <span className="focusHeaderIcon"><Activity/></span>
        <div><span className="focusEyebrow">OPTICAL WORKBENCH</span><h2>Focus Check</h2></div>
        <span className="focusHeaderMode"><i/>{live.grabbing?'Live grab':system?.mode==='SETUP'?'Setup':'Image analysis'}</span>
        <button className="focusIconButton" onClick={onClose} aria-label="Close Focus Check"><X/></button>
      </header>
      <nav className="focusTabs" aria-label="Focus Check sections">{TABS.map((item,index)=><button key={item.key} aria-pressed={tab===item.key&&!limitsOpen} disabled={busy||liveBusy||(focusConfig?.valid===false&&item.key!=='camera'&&item.key!=='general')} title={focusConfig?.valid===false?focusConfig.validation_error:undefined} onClick={()=>{setTab(item.key);setLimitsOpen(false);closeInputs()}}><span className="focusTabNumber">0{index+1}</span>{item.label}</button>)}</nav>
      <div className="focusToolbar">
        <div className="focusInputActions">
          <select aria-label="Camera head" value={head} disabled={busy||liveBusy} onChange={event=>{setHead(Number(event.target.value));closeInputs()}}>{Array.from({length:Math.max(head,headCount)},(_,index)=><option key={index+1} value={index+1}>Head {index+1}</option>)}</select>
          <select aria-label="Focus capture source" value={liveScope==='head'?'head':activeChannel} disabled={busy||liveBusy} onChange={event=>{
            if(event.target.value==='head'){setLiveScope('head');return}
            setActiveChannel(event.target.value as Channel);setLiveScope('camera');
          }}><option value="head">Four-camera head</option><optgroup label="Single camera">{CHANNELS.map(channel=><option key={channel.key} value={channel.key}>{channel.name}</option>)}</optgroup></select>
          {system?.mode==='AUTO'&&<button type="button" disabled={busy} onClick={()=>void switchToSetup()}>Setup</button>}
          {canTune&&!liveReady&&<button type="button" disabled={busy||liveBusy||!(liveScope==='head'?headCameras.length===4:selectedCamera)} onClick={()=>void connectForFocus()}>{liveScope==='head'?'Connect head':'Connect camera'}</button>}
          {canTune&&liveReady&&<button type="button" disabled={busy||liveBusy} onClick={()=>void disconnectFocus()}>Disconnect</button>}
          <button type="button" title="Capture a connected camera or head in Setup" disabled={busy||liveBusy||limitsOpen||!liveReady} onClick={()=>void live.snap()}><Camera/>Snap</button>
          <button type="button" title="Connect the selected camera input if needed and load a fresh live frame" disabled={busy||liveBusy||limitsOpen||(!liveReady&&(!canTune||!(liveScope==='head'?headCameras.length===4:selectedCamera)))} onClick={()=>void loadLiveFrame()}><Camera/>Load live frame</button>
          <button className="focusPrimary" type="button" disabled={!live.grabbing&&(busy||liveBusy||limitsOpen||!liveReady)} onClick={()=>live.grabbing?live.stop():void live.start()}>{live.grabbing?<Square/>:<Play/>}{live.grabbing?'Stop grab':'Grab'}</button>
        </div>
        <div className="focusInputActions focusFileActions">
          <details className="focusFileMenu" ref={filesMenu} onKeyDown={event=>{if(event.key==='Escape'&&filesMenu.current?.open){event.stopPropagation();filesMenu.current.open=false;filesMenu.current.querySelector('summary')?.focus()}}}>
            <summary><FolderOpen/>Open images<ChevronDown/></summary>
            <div>
              <button type="button" disabled={busy||liveBusy||limitsOpen} onClick={()=>{if(filesMenu.current)filesMenu.current.open=false;openCanvasPicker(activeChannel)}}>Image files</button>
              <button type="button" disabled={busy||liveBusy||limitsOpen} onClick={()=>{if(filesMenu.current)filesMenu.current.open=false;snapshotInputRef.current?.click()}}>Lens snapshot ZIP</button>
            </div>
          </details>
          <button type="button" disabled={!hasResults||busy} onClick={()=>{setReference(results);setNotice('Current measurements pinned as the comparison reference.')}}>Pin values</button>
          {tab==='camera'&&canTune&&<button type="button" disabled={busy||liveBusy} onClick={()=>void discoverFocusCameras()}><Camera/>Discover</button>}
          {ROLE_RANK[role]>=ROLE_RANK.Service&&<button type="button" aria-pressed={limitsOpen} disabled={busy||liveBusy||!focusConfig} onClick={()=>{setLimitsOpen(value=>!value);closeInputs()}}>Evaluation limits</button>}
        </div>
      </div>
      <nav className="focusChannelRail" aria-label="Camera view">{CHANNELS.map(channel=><button key={channel.key} aria-pressed={activeChannel===channel.key} disabled={liveBusy&&liveScope==='camera'} onClick={()=>{setActiveChannel(channel.key);closeInputs()}} title={channel.name}><i className={files[channel.key]?'loaded':''}/>{channel.short}</button>)}</nav>
      {limitsOpen&&focusConfig?<FocusLimitsEditor config={focusConfig} editable={canTune} onSave={saved=>{setFocusConfig(saved);setResults({});setNotice('Focus limits saved. Run the checks again to apply the new ranges.')}}/>:<section className="focusCameraGrid" aria-label="Four camera views">{CHANNELS.map(channel=>{
        const value=results[`${head}:${testTab}:${channel.key}`];
        const baseline=reference[`${head}:${testTab}:${channel.key}`];
        const assignment=headCameras.find(item=>item.channel===channel.key);
        const connection=assignment?inventory?.connected[assignment.id]:undefined;
        const imageUrl=uploaded?.head===head?previewUrl(uploaded.datasetId,uploaded.sampleId,channel.key):previews[channel.key];
        const viewKey=`${head}:${channel.key}`;
        const view=views[viewKey]||DEFAULT_VIEW;
        const imageSize=imageSizes[viewKey];
        const profile=cameraConfig?.cameras.find(item=>item.head===head&&(item.channel==='f'?'n':item.channel)===channel.key);
        return <article key={channel.key} className={`focusCameraCard ${value?`is-${value.status}`:''} ${activeChannel===channel.key?'is-active-channel':''}`}>
          <header className="focusCardHeader" onContextMenu={event=>{event.preventDefault();if(!openImageWindow(imageUrl,channel.name))setNotice('Load an image and allow popups to open an image window.')}} onDoubleClick={()=>openImageWindow(imageUrl,channel.name)} title="Double-click or right-click to open image window"><span className="focusCardChannel">{channel.short}</span><b>{channel.name}</b><span className={`focusCardState ${value?`status-${value.status}`:''}`}>{value?value.status==='green'?'GOOD':value.status==='yellow'?'ACCEPTABLE':value.status==='unavailable'?'N/A':'OUT OF RANGE':files[channel.key]?'LOADED':'EMPTY'}</span></header>
          <div className={`focusCardImage ${files[channel.key]?'can-pan':''}`} ref={element=>{stageRefs.current[viewKey]=element}}
            onClick={event=>{if((event.target as Element).closest('button,.focusViewportTools'))return;if(suppressCanvasClickRef.current){suppressCanvasClickRef.current=false;return}openCanvasPicker(channel.key)}}
            onPointerDown={event=>{if(event.button!==0||(event.target as Element).closest('button,.focusViewportTools'))return;suppressCanvasClickRef.current=false;if(!files[channel.key])return;dragRef.current={key:viewKey,x:event.clientX,y:event.clientY,offsetX:view.offsetX,offsetY:view.offsetY,moved:false};event.currentTarget.setPointerCapture(event.pointerId)}}
            onPointerMove={event=>{if(view.probe)updateProbe(viewKey,event);const drag=dragRef.current;if(drag?.key!==viewKey)return;const dx=event.clientX-drag.x;const dy=event.clientY-drag.y;if(Math.hypot(dx,dy)>5)drag.moved=true;if(drag.moved)changeView(viewKey,{offsetX:drag.offsetX+dx,offsetY:drag.offsetY+dy})}}
            onPointerUp={()=>{if(dragRef.current?.key===viewKey)suppressCanvasClickRef.current=dragRef.current.moved;dragRef.current=null}}
            onPointerCancel={()=>{suppressCanvasClickRef.current=true;dragRef.current=null}}
            onWheel={event=>{if(!files[channel.key])return;event.preventDefault();changeView(viewKey,{zoom:Math.min(3,Math.max(1,Math.round((view.zoom+(event.deltaY<0?.1:-.1))*10)/10))})}}>
            {files[channel.key]&&!failedPreviews[channel.key]&&imageUrl?<img src={imageUrl} draggable={false} alt={`${channel.name} focus image`} style={{transform:`translate(${view.offsetX}px, ${view.offsetY}px) scale(${view.zoom})`}} onLoad={event=>cacheImagePixels(viewKey,event.currentTarget)} onError={()=>setFailedPreviews(current=>({...current,[channel.key]:true}))}/>:<div className="focusImageEmpty"><FileImage/>{files[channel.key]?<span>{failedPreviews[channel.key]?'Preview unavailable':'Preparing preview…'}</span>:<button type="button" disabled={busy} onClick={()=>openCanvasPicker(channel.key)} aria-label={`Load images from ${channel.name} canvas`}><ImagePlus/>Load 3–4 images</button>}</div>}
            {files[channel.key]&&<button type="button" className="focusCanvasPicker" disabled={busy} onClick={()=>openCanvasPicker(channel.key)} aria-label={`Load images from ${channel.name} canvas. Select one image for this slot or three to four images for automatic illumination matching.`} title="Load 3–4 images automatically, or replace this image"><ImagePlus/></button>}
            {view.crosshair&&files[channel.key]&&!failedPreviews[channel.key]&&imageUrl&&imageSize&&imageSize.src===imageUrl&&imageSize.width>0&&imageSize.height>0&&<svg className="focusImageGuides" viewBox={`0 0 ${imageSize.width} ${imageSize.height}`} preserveAspectRatio="xMidYMid meet" style={{transform:`translate(${view.offsetX}px, ${view.offsetY}px) scale(${view.zoom})`}} aria-hidden="true"><line x1="0" y1={imageSize.height/2} x2={imageSize.width} y2={imageSize.height/2} vectorEffect="non-scaling-stroke"/><line x1={imageSize.width/2} y1="0" x2={imageSize.width/2} y2={imageSize.height} vectorEffect="non-scaling-stroke"/></svg>}
            {files[channel.key]&&<div className="focusViewportTools" aria-label={`${channel.name} image controls`}><button title="Zoom out" aria-label={`Zoom out ${channel.name}`} onClick={()=>changeView(viewKey,{zoom:Math.max(1,Math.round((view.zoom-.1)*10)/10)})}><ZoomOut/></button><span>{Math.round(view.zoom*100)}%</span><button title="Zoom in" aria-label={`Zoom in ${channel.name}`} onClick={()=>changeView(viewKey,{zoom:Math.min(3,Math.round((view.zoom+.1)*10)/10)})}><ZoomIn/></button><button title="Reset view" aria-label={`Reset ${channel.name} view`} onClick={()=>changeView(viewKey,DEFAULT_VIEW)}><RotateCcw/></button><button className={view.crosshair?'active':''} title="Toggle crosshair" aria-label={`Toggle ${channel.name} crosshair`} onClick={()=>changeView(viewKey,{crosshair:!view.crosshair})}><Crosshair/></button><button className={view.probe?'active':''} title="Toggle image coordinates and gray value" aria-label={`Toggle ${channel.name} coordinates and gray value`} onClick={()=>changeView(viewKey,{probe:!view.probe})}><MousePointer2/></button></div>}
            {view.probe&&files[channel.key]&&<span className="focusCoordinate" ref={element=>{probeRefs.current[viewKey]=element}}>X — · Y — · Gray —</span>}
          </div>
          <div className="focusCardData">
            {tab==='camera'?<div className="focusCameraReadout">
              <span className="focusConnection" title={connection?.connected?'Camera parameters apply automatically; Grab streams new frames.':'Offline images do not change when camera parameters are edited.'}><i className={connection?.connected?'ready':''}/>{connection?.connected?'Live adjustments':assignment?'Disconnected':'Unassigned'}</span>
              {assignment&&<span className="focusSerial">{assignment.serial}</span>}
              <FocusCameraProfile channel={channel.key} profile={profile} assignment={assignment} devices={devices} inventory={inventory} disabled={liveProfileReadOnly} assignmentDisabled={profileReadOnly} canTune={canTune} onAssign={serial=>void assignLiveCamera(channel.key,serial)} onChange={updateCamera} onAdd={()=>addCamera(channel.key)} onSaveAssignment={()=>profile&&void assignCamera(profile.id)}/>
              <MetricRows tab="general" result={value} reference={baseline} role={role} config={focusConfig} channel={channel.key} onExplain={setNotice}/>
            </div>:tab==='general'?<div className="focusGeneralData">
              <MetricRows tab={tab} result={value} reference={baseline} role={role} config={focusConfig} channel={channel.key} onExplain={setNotice}/>
              <div className="focusProfiles"><ProfilePlot src={files[channel.key]&&!failedPreviews[channel.key]?imageUrl:undefined} axis="horizontal" view={view} stage={stageRefs.current[viewKey]}/><ProfilePlot src={files[channel.key]&&!failedPreviews[channel.key]?imageUrl:undefined} axis="vertical" view={view} stage={stageRefs.current[viewKey]}/></div>
            </div>:<div className="focusTestData"><div className="focusMeasurementHeading"><span>Measurements</span><span>Value</span></div><MetricRows tab={tab} result={value} reference={baseline} role={role} config={focusConfig} channel={channel.key} onExplain={setNotice}/>{value?.note&&<small className="focusCalibrationNote" title={value.note}>{value.note}</small>}<div className="focusRangeLegend"><span><i className="good"/>Optimal</span><span><i className="acceptable"/>Acceptable</span><span><i className="outside"/>Outside range</span></div></div>}
          </div>
          <footer className="focusCardFooter">
            <span title={files[channel.key]?.name}>{files[channel.key]?.name||'BMP / TIFF / PNG'}</span>
            <input ref={element=>{inputRefs.current[channel.key]=element}} type="file" accept={FOCUS_ACCEPT} hidden aria-label={`Load ${channel.name} image`} onChange={event=>{chooseFile(channel.key,event.target.files?.[0]);event.target.value=''}}/>
            {tab==='camera'&&<button type="button" aria-expanded={inputChannel===channel.key} aria-controls={inputChannel===channel.key?'focus-camera-inputs':undefined} aria-label={`Camera inputs for ${channel.name}`} onClick={event=>openInputs(channel.key,event.currentTarget)}><SlidersHorizontal/>Inputs</button>}
            {assignment&&connection?.connected&&<button type="button" disabled={busy||liveBusy||!canTune} aria-label={`Zoom and tune ${channel.name}`} onClick={()=>setTuningCamera(assignment)}><Maximize2/>Tune</button>}
            <button disabled={busy||liveBusy} onClick={()=>inputRefs.current[channel.key]?.click()}><ImagePlus/>{files[channel.key]?'Replace':'Load'}</button>
          </footer>
        </article>})}</section>}
      {inputChannel&&inputName&&!limitsOpen&&<section id="focus-camera-inputs" className="focusCameraInputs" data-side={inputChannel==='p'||inputChannel==='n'?'left':'right'} aria-label={`Camera inputs for ${inputName}`} onKeyDown={event=>{if(event.key==='Escape'){event.stopPropagation();closeInputs(true)}}}>
        <header><span className="focusInputsIcon"><SlidersHorizontal/></span><div><h3>{inputName}</h3><span>Head {head} · Camera inputs</span></div><button className="focusIconButton" type="button" aria-label="Close camera inputs" onClick={()=>closeInputs(true)}><X/></button></header>
        <label className="focusGroupSelect"><span>Input group</span><select ref={inputGroupRef} value={inputGroup} onChange={event=>setInputGroup(event.target.value as InputGroup)}>
          <option value="assignment">Camera assignment</option>
          <option value="live" disabled={!inputConnection?.connected}>Live camera parameters</option>
          <optgroup label="Saved camera profile"><option value="capture">Capture</option><option value="sensor">Sensor</option><option value="lighting">Lighting</option></optgroup>
        </select></label>
        {inputGroup==='live'?inputAssignment&&inputConnection?.connected&&<CameraParameterEditor key={inputAssignment.id} camera={inputConnection} editable={canTune&&!busy} busy={live.changing}
          onApply={changes=>void live.change(async()=>{
            updateConnection(inputAssignment.id,await hardwareApi.configure(inputAssignment.id,changes));
            if(inputCamera){setCameraConfig(current=>current?{...current,cameras:current.cameras.map(item=>item.id===inputCamera.id?{...item,...changes}:item)}:current);pendingProfiles.current.delete(inputCamera.id);pendingParameters.current.delete(inputCamera.id)}
            await captureLive(inputAssignment);
            setNotice(`${inputName} settings applied. Live image refreshed.`);
          })}/>:inputGroup==='assignment'?<div className="focusAssignmentInputs">
            {canTune&&<>
              <div className="focusDiscover"><label>Available cameras<select value={inputAssignment?.serial||''} disabled={busy||liveBusy||Object.values(inventory?.connected||{}).some(camera=>camera.connected)} onChange={event=>void assignLiveCamera(inputChannel,event.target.value)}>
                <option value="">Select a camera</option>
                {inputAssignment&&!devices.some(device=>device.serial===inputAssignment.serial)&&<option value={inputAssignment.serial}>{inputAssignment.serial}</option>}
                {devices.filter(device=>device.serial===inputAssignment?.serial||!inventory?.config.cameras.some(item=>item.enabled&&item.serial===device.serial)).map(device=><option key={device.serial} value={device.serial}>{device.mac||device.serial} · {device.model}</option>)}
              </select></label><button type="button" disabled={busy||liveBusy} onClick={()=>void discoverFocusCameras()}>Discover</button></div>
            </>}
            {inputCamera?<><label>Saved profile MAC address<input list="focus-known-macs" value={inputCamera.mac_address} disabled={profileReadOnly} onChange={event=>updateCamera(inputCamera.id,'mac_address',event.target.value)}/></label>
              <button type="button" disabled={profileReadOnly||!inputCamera.mac_address||inputCamera.mac_address==='UNASSIGNED'} onClick={()=>void assignCamera(inputCamera.id)}><Camera/>{inputCamera.assigned?'Update assignment':'Assign camera'}</button></>:<button type="button" disabled={!cameraConfig||profileReadOnly} onClick={()=>addCamera(inputChannel)}>Add camera profile</button>}
          </div>:inputCamera?<>
            <div className="focusParameterGrid">{SAVED_INPUTS[inputGroup].map(field=><label key={field.key}>
              <span>{field.label}{'unit' in field&&<small>{field.unit}</small>}</span>
              <input type="number" min={field.min} max={field.max} step={'step' in field?field.step:1} value={inputCamera[field.key]} disabled={profileReadOnly} onChange={event=>updateCamera(inputCamera.id,field.key,event.target.value)}/>
            </label>)}</div>
            {inputGroup==='sensor'&&<label className="focusReverse"><input type="checkbox" checked={!!inputCamera.reverse_x} disabled={profileReadOnly||!canTune} onChange={event=>updateCamera(inputCamera.id,'reverse_x',String(event.target.checked))}/>Reverse X</label>}
            {inputGroup==='lighting'&&<small className="focusLightingNote">Live lighting adjustment requires the station controller adapter.</small>}
          </>:<button type="button" disabled={!cameraConfig||profileReadOnly} onClick={()=>addCamera(inputChannel)}>Add camera profile</button>}
      </section>}
      <footer className="focusFooter focusCommandBar">
        <div className="focusFooterStatus"><span className="focusToolbarStatus"><i className={count===4?'ready':''}/>{count} / 4 images loaded</span><p role="status" title={notice}>{busy&&<Loader2 className="focusSpin"/>}<span>{notice}</span></p></div>
        {!limitsOpen&&<div className="focusActions">
          <button className="focusSecondary" disabled={busy||liveBusy||count===0} onClick={()=>{replaceImages(head,{});setReference({});setNotice('Images cleared.')}}><RotateCcw/>Clear</button>
          <button className="focusSecondary" disabled={busy||count===0||liveBusy} onClick={()=>void saveImages()} title="Save original images as ZIP"><Download/>Images</button>
          <button className="focusSecondary" disabled={!hasResults||busy||liveBusy} onClick={()=>void saveValues()} title="Save all configured focus values"><Download/>Save values</button>
          <button className="focusSecondary" disabled={!count||busy||liveBusy} onClick={()=>void savePackage()} title="Download data package and open its PDF report"><Save/>Data package</button>
          {tab==='camera'?<button className="focusPrimary" disabled={profileReadOnly||!cameraConfig} onClick={()=>void saveCamera()} title="Save camera configuration to Outbox"><Save/>Save to Outbox</button>:<button className="focusPrimary" disabled={busy||liveBusy||count===0||focusConfig?.valid===false} onClick={()=>void evaluate()}>{busy?<Loader2 className="focusSpin"/>:<SlidersHorizontal/>}Run check</button>}
        </div>}
      </footer>
    </div>
    {tuningCamera&&tuningConnection?.connected&&<CameraLiveView camera={tuningCamera} connection={tuningConnection} editable={canTune}
      onUpdate={value=>updateConnection(tuningCamera.id,value)} onClose={()=>setTuningCamera(null)}/>}
  </div>;
}

function FocusCameraProfile({channel,profile,assignment,devices,inventory,disabled,assignmentDisabled,canTune,onAssign,onChange,onAdd,onSaveAssignment}:{
  channel:Channel;profile?:CameraSlot;assignment?:CameraAssignment;devices:CameraDevice[];inventory:FocusCameraInventory|null;disabled:boolean;assignmentDisabled:boolean;canTune:boolean;
  onAssign:(serial:string)=>void;onChange:(id:string,key:keyof CameraSlot,value:string)=>void;onAdd:()=>void;onSaveAssignment:()=>void;
}){
  const connected=Object.values(inventory?.connected||{}).some(item=>item.connected);
  const channelName=CHANNELS.find(item=>item.key===channel)!.name;
  return <div className="focusInlineProfile">
    <div className="focusInlineAssignment">
      <label><span>Available camera</span><select aria-label={`${channelName} available camera`} value={assignment?.serial||''} disabled={assignmentDisabled||!canTune||connected} onChange={event=>onAssign(event.target.value)}>
        <option value="">Select camera</option>
        {assignment&&!devices.some(item=>item.serial===assignment.serial)&&<option value={assignment.serial}>{assignment.serial}</option>}
        {devices.filter(item=>item.serial===assignment?.serial||!inventory?.config.cameras.some(camera=>camera.enabled&&camera.serial===item.serial)).map(item=><option key={item.serial} value={item.serial}>{item.mac||item.serial} · {item.model}</option>)}
      </select></label>
      {profile?<div className="focusInlineMac"><label><span>Profile MAC</span><input aria-label={`${channelName} profile MAC`} list="focus-known-macs" value={profile.mac_address} disabled={assignmentDisabled} onChange={event=>onChange(profile.id,'mac_address',event.target.value)}/></label><button type="button" title="Save profile camera assignment to Outbox" disabled={assignmentDisabled||!profile.mac_address||profile.mac_address==='UNASSIGNED'} onClick={onSaveAssignment}>Assign</button></div>:<button type="button" disabled={assignmentDisabled} onClick={onAdd}>Add camera profile</button>}
    </div>
    {profile&&<fieldset className="focusInlineFields" disabled={disabled}>
      <legend className="focusVisuallyHidden">{channelName} camera profile</legend>
      {(['capture','sensor','lighting'] as const).map(group=><div key={group} className={`focusInlineGroup focusInlineGroup-${group}`}>
        <h4>{group==='capture'?'Acquisition':group==='sensor'?'Sensor & framing':'Illumination'}{group==='lighting'&&<span title="Saved configuration only. Live lighting requires a station controller adapter.">Profile only</span>}</h4>
        <div>{SAVED_INPUTS[group].map(field=><label key={field.key} title={`${field.label}: ${field.min}–${field.max}${'unit' in field?` ${field.unit}`:''}`}><span>{field.label}{'unit' in field&&<small> {field.unit}</small>}</span><input type="number" aria-label={`${channelName} ${field.label}`} min={field.min} max={field.max} step={'step' in field?field.step:1} value={profile[field.key]} onChange={event=>onChange(profile.id,field.key,event.target.value)}/></label>)}{group==='sensor'&&<label className="focusInlineReverse"><span>Reverse X</span><input type="checkbox" aria-label={`${channelName} Reverse X`} checked={!!profile.reverse_x} disabled={!canTune} onChange={event=>onChange(profile.id,'reverse_x',String(event.target.checked))}/></label>}</div>
      </div>)}
    </fieldset>}
  </div>;
}

const LIMIT_FIELDS=[
  ['acceptable_min','Acceptable min'],
  ['optimum_min','Optimum min'],
  ['optimum_max','Optimum max'],
  ['acceptable_max','Acceptable max'],
] as const;

function FocusLimitsEditor({config,editable,onSave}:{config:FocusConfiguration;editable:boolean;onSave:(config:FocusConfiguration)=>void}){
  const[draft,setDraft]=useState(config);
  const[channel,setChannel]=useState<Channel|''>('');
  const[error,setError]=useState('');
  const[saving,setSaving]=useState(false);
  const overrides=channel?draft.channel_limits?.[channel]||[]:[];
  const rows=new Map(draft.limits.map(limit=>[limit.key,limit]));
  for(const override of overrides)rows.set(override.key,override);
  const dirty=JSON.stringify(draft)!==JSON.stringify(config);
  function update(row:FocusLimit){
    setError('');
    if(channel){
      setDraft(current=>({...current,channel_limits:{...current.channel_limits,[channel]:[...overrides.filter(limit=>limit.key!==row.key),row]}}));
    }else{
      setDraft(current=>({...current,limits:current.limits.map(limit=>limit.key===row.key?row:limit)}));
    }
  }
  async function save(){
    setSaving(true);setError('');
    try{
      const saved=await api.saveFocusConfig({limits:draft.limits,channel_limits:draft.channel_limits||{}});
      const next={...config,...saved,valid:true,validation_error:undefined};
      setDraft(next);
      onSave(next);
    }catch(cause){setError((cause as Error).message)}
    finally{setSaving(false)}
  }
  return <section className="focusLimitsEditor" aria-label="Focus evaluation limits">
    <div className="focusLimitsTools">
      <label>Illumination <select value={channel} onChange={event=>setChannel(event.target.value as Channel|'')} disabled={saving}>
        <option value="">All cameras</option>
        {CHANNELS.map(item=><option key={item.key} value={item.key}>{item.name}</option>)}
      </select></label>
      <span role="status">{error||(!editable?'Switch to Setup and sign in as Service or Administrator to edit.':'Camera-specific limits override the shared ranges.')}</span>
      {channel&&overrides.length>0&&<button disabled={!editable||saving} onClick={()=>setDraft(current=>{
        const next={...current.channel_limits};delete next[channel];return {...current,channel_limits:next};
      })}>Use shared ranges</button>}
      <button disabled={!editable||!dirty||saving} onClick={()=>void save()}>Save limits</button>
    </div>
    <div className="focusLimitsTable">
      <table><thead><tr><th>Measurement</th><th>Enabled</th>{LIMIT_FIELDS.map(([key,label])=><th key={key}>{label}</th>)}</tr></thead>
        <tbody>{[...rows.values()].map(row=><tr key={row.key}>
          <th scope="row">{row.label}</th>
          <td><input type="checkbox" aria-label={`Enable ${row.label}`} checked={row.enabled!==false} disabled={!editable||saving} onChange={event=>update({...row,enabled:event.target.checked})}/></td>
          {LIMIT_FIELDS.map(([key,label])=><td key={key}><input type="number" step="any" aria-label={`${row.label} ${label}`}
            value={Number.isFinite(row[key])?row[key]:''} disabled={!editable||saving}
            onChange={event=>update({...row,[key]:event.target.valueAsNumber})}/></td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </section>;
}

function MetricRows({tab,result,reference,role,config,channel,onExplain}:{tab:TestTab;result?:FocusResult;reference?:FocusResult;role:Role;config:FocusConfiguration|null;channel:Channel;onExplain:(message:string)=>void}){
  const expected=visibleMetrics(tab,role,config,channel);
  const extra=result?.metrics.filter(metric=>!EXPECTED_METRICS[tab].some(item=>item.key===metric.key))||[];
  const difference=(metric?:Metric)=>{
    const base=reference?.metrics.find(item=>item.key===metric?.key)?.value;
    return metric?.value==null||base==null?null:metric.value-base;
  };
  return <div className="focusCompactMetrics">{expected.map(item=>{
    const metric=result?.metrics.find(value=>value.key===item.key);
    const detail=metric?.reason|| (metric?`${metric.label}: optimum ${metric.optimum.join('–')}; acceptable ${metric.acceptable.join('–')}.`:'');
    const delta=difference(metric);
    return <div key={item.key} className={`focusCompactMetric ${metric?'has-range':''}`} title={detail||'Not reported by the current focus backend'} role={metric?'button':undefined} tabIndex={metric?0:undefined} onClick={()=>metric&&onExplain(detail)} onKeyDown={event=>{if(metric&&(event.key==='Enter'||event.key===' ')){event.preventDefault();onExplain(detail)}}}><span>{metric?.label||item.label}</span><b className={metric?`status-${metric.status}`:'is-unavailable'}>{typeof metric?.value==='number'&&Number.isFinite(metric.value)?metric.value.toFixed(2):'—'}{delta!==null&&<small className="focusDelta"> {delta>=0?'+':''}{delta.toFixed(2)}</small>}</b></div>;
  })}{extra.map(metric=>{const detail=metric.reason||`${metric.label}: optimum ${metric.optimum.join('–')}; acceptable ${metric.acceptable.join('–')}.`;return <div key={metric.key} className="focusCompactMetric has-range" title={detail} role="button" tabIndex={0} onClick={()=>onExplain(detail)} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onExplain(detail)}}}><span>{metric.label}</span><b className={`status-${metric.status}`}>{typeof metric.value==='number'&&Number.isFinite(metric.value)?metric.value.toFixed(2):'—'}</b></div>})}</div>;
}

function ProfilePlot({src,axis,view,stage}:{src?:string;axis:'horizontal'|'vertical';view:ImageView;stage?:HTMLDivElement|null}){
  const[values,setValues]=useState<number[]>([]);
  const[size,setSize]=useState({width:0,height:0});
  useEffect(()=>{if(!stage)return;const observer=new ResizeObserver(()=>{const box=stage.getBoundingClientRect();setSize({width:box.width,height:box.height})});observer.observe(stage);return()=>observer.disconnect()},[stage]);
  useEffect(()=>{
    if(!src){setValues([]);return}
    let active=true;
    const image=new Image();
    image.onload=()=>{
      try{
        const box=stage?.getBoundingClientRect();
        if(!box?.width||!box.height)return;
        const scale=256/Math.max(box.width,box.height);
        const canvas=document.createElement('canvas');canvas.width=Math.max(1,Math.round(box.width*scale));canvas.height=Math.max(1,Math.round(box.height*scale));
        const context=canvas.getContext('2d',{willReadFrequently:true});if(!context)return;
        context.fillStyle='#000';context.fillRect(0,0,canvas.width,canvas.height);
        const fitted=Math.min(box.width/image.width,box.height/image.height)*scale;
        const drawWidth=image.width*fitted*view.zoom;
        const drawHeight=image.height*fitted*view.zoom;
        context.drawImage(image,(canvas.width-drawWidth)/2+view.offsetX*scale,(canvas.height-drawHeight)/2+view.offsetY*scale,drawWidth,drawHeight);
        const pixels=context.getImageData(0,0,canvas.width,canvas.height).data;
        const next=Array.from({length:48},(_,index)=>{
          const x=axis==='horizontal'?Math.round(index*(canvas.width-1)/47):Math.floor(canvas.width/2);
          const y=axis==='vertical'?Math.round(index*(canvas.height-1)/47):Math.floor(canvas.height/2);
          const offset=(y*canvas.width+x)*4;
          return Math.round((pixels[offset]*.2126+pixels[offset+1]*.7152+pixels[offset+2]*.0722));
        });
        if(active)setValues(next);
      }catch{if(active)setValues([])}
    };
    image.onerror=()=>{if(active)setValues([])};
    image.src=src;
    return()=>{active=false};
  },[src,axis,view.zoom,view.offsetX,view.offsetY,stage,size.width,size.height]);
  const points=values.map((value,index)=>`${index*100/47},${30-value*28/255}`).join(' ');
  return <div className="focusProfile"><span>{axis==='horizontal'?'Horizontal':'Vertical'} brightness</span><svg viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label={`${axis} brightness profile`}><path d="M0 15H100"/>{values.length>0&&<polyline points={points}/>}</svg></div>;
}

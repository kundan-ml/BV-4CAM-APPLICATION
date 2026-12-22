// Browser-only fixtures: intercept every HTTP API request; never control real hardware.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const WebSocket=require('next/dist/compiled/ws');
const sharp=require('sharp');
const base=process.argv[2]||'http://127.0.0.1:3000';
const output=path.resolve(process.argv[3]||'../../build-cache/development/hardware-qa');
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'hardware-ui-qa-'));
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const errors=[],mutations=[];
let chrome,browser,tab,image,sequence=0,role='Service';
let headInspections=0,headInFlight=0,heldInspection=null,failHeadInspection=false;
let focusCaptures=0;
let stationMode='SETUP',modeDataset=false,modeJob=null,modeSequence=0,loadedPath='',resumedRun='';
let idleSeconds=1800;
const recipes=[];let recipeReads=0;
const diagnostics={generated_at:new Date().toISOString(),application:{service:'BV 4CAM',backend_version:'3',python_version:'3.12',platform:'fixture',architecture:'x64',uptime_seconds:120},pipeline:{order:['detection'],execution:'all',ready:true,stages:[{model:'detection',selected:true,status:'ready',configuration_valid:true,model_file_present:true,runtime_available:true,channels:['n'],device:'cpu',revision:'fixture',message:'Configured. Loading is verified during real inference.'},{model:'classification',selected:false,status:'unavailable',configuration_valid:false,channels:['h'],message:'Model file not configured.'},{model:'rule-based',selected:false,status:'unverified',configuration_valid:true,channels:['h','d','n','p'],message:'Actual runtime validation is required.'}]},inference:{active_frames:0,resetting:false,cleanup_error:false,lanes:{ml:{workers:1,capacity:2,submitted:12,completed:12,failed:0,running:0,queued:0,waiting:0,last_execution_ms:25.2,last_queue_ms:0.3}}},recording:{active:true,scheduled:false,queue_available:true,pending_lenses:2,failed_lenses:1,queue_capacity:256,saved_lenses:10,saved_images:40,last_saved_at:new Date().toISOString()},storage:[{purpose:'data',path:'/fixture/data',exists:true,is_directory:true,writable:true,free_bytes:100*1024**3,total_bytes:256*1024**3,free_percent:39,reserve_bytes:1024**3,status:'ready',message:'Storage is available.'}],hardware:{camera_connections:4,production_trigger_ready:false,acquisition_mode:'manual commissioning'},warnings:[]};
const camera={id:'camera-1',name:'Camera 1',serial:'25510735',channel:'n',head:1,enabled:true};
const headCameras=[camera,{...camera,id:'camera-2',name:'Camera 2',serial:'25502117',channel:'h'},{...camera,id:'camera-3',name:'Camera 3',serial:'25634402',channel:'p'},{...camera,id:'camera-4',name:'Camera 4',serial:'25502118',channel:'d'}];
const cameraState=item=>({serial:item.serial,connected:true,width:640,height:480,exposure_us:{value:100,min:1,max:10000,writable:true},gain:{value:0,min:0,max:48,writable:true}});
const capturedFrame=item=>({camera_id:item.id,serial:item.serial,channel:item.channel,width:640,height:480,pixel_format:'Mono8',captured_at:new Date().toISOString(),sequence:++sequence});
const inspectedFrame=item=>({channel:item.channel,image_path:'fixture',status:'NOK',defects:[],measurements:{width_px:640,height_px:480,inspection_scope:'four-illumination-test'},engine:'fixture',elapsed_ms:12.4});
let inventory={config:{cameras:[camera],peripherals:[]},connected:{},provider:'fixture',location:'local',acquisition_mode:'test-snapshot',peripheral_states:[]};
const config={inspection_model_type:'ml',ml_model_type:'detection',station_name:'Fixture',line_name:'Fixture',installation_name:'Fixture',station_index:1,wt_capacity:16,role:'Service',plc_ams_net_id:'5.1.204.160.1.1',plc_port:801,triggerbox_ip:'192.168.10.40',autologoff_minutes:30,spc_image_path:'./storage/spc',csv_memory_interval_minutes:10,csv_memory_enabled:true,csv_retention_minutes:10080,camera_trigger_pulse_distance_ms:150,image_processing_timeout_ms:2500,channel_labels:{h:'Telecentric',d:'Dark Field',n:'Diffuse',p:'Phase'},image_format:'BMP'};
function connect(url){
  const ws=new WebSocket(url),pending=new Map(),events=new Map();let id=0;
  const ready=new Promise((resolve,reject)=>{ws.once('open',resolve);ws.once('error',reject)});
  ws.on('message',raw=>{const value=JSON.parse(String(raw));if(value.id){const call=pending.get(value.id);if(!call)return;pending.delete(value.id);value.error?call.reject(Error(value.error.message)):call.resolve(value.result)}else for(const callback of events.get(value.method)||[])callback(value.params)});
  return {ready,on(name,fn){events.set(name,[...(events.get(name)||[]),fn])},send(method,params={}){return new Promise((resolve,reject)=>{const serial=++id;pending.set(serial,{resolve,reject});ws.send(JSON.stringify({id:serial,method,params}))})},close(){ws.close()}};
}
async function evaluate(expression){const value=await tab.send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(value.exceptionDetails)throw Error(value.exceptionDetails.exception?.description||value.exceptionDetails.text);return value.result.value}
async function waitFor(expression,label){for(let i=0;i<250;i++){if(await evaluate(`Boolean(${expression})`))return;await delay(100)}throw Error(`Timed out: ${label}`)}
async function click(text,scope='.hardwarePanel'){await evaluate(`(()=>{const button=[...document.querySelectorAll(${JSON.stringify(scope+' button')})].find(item=>item.textContent.trim()===${JSON.stringify(text)});if(!button||button.disabled)throw Error('Missing/disabled button: '+${JSON.stringify(text)});button.click()})()`)}
function pauseHeadInspection(position){
  const started=Promise.withResolvers(),response=Promise.withResolvers();
  heldInspection={position,arrived:started.resolve,ready:response.promise};
  return {started:Promise.race([started.promise,delay(5000).then(()=>{throw Error(`Inspection ${position} did not start`)})]),release:response.resolve};
}
async function fixture(event){
  const route=new URL(event.request.url).pathname,method=event.request.method;
  let body={};
  let binary=false;
  let responseCode=200;
  if(!['GET','HEAD','OPTIONS'].includes(method)){mutations.push({route,method});assert(route.includes('/hardware')||route.endsWith('/auth/activity')||route.endsWith('/setup/focus/live/1')||route.endsWith('/system/settings')||(process.argv.includes('--mode-only')&&(route.endsWith('/system/mode')||(route.endsWith('/inspect/mode-fixture/run')||route.endsWith('/jobs/mode-job/cancel')||route.endsWith('/datasets/from-path'))))||(process.argv.includes('--workstation-only')&&(route.includes('/inspection-recipes')||route.startsWith('/api/backend/diagnostics/')||route.startsWith('/api/backend/maintenance/')||route.endsWith('/auth/password'))),'Only owned fixture mutations are expected')}
  if(route.endsWith('/hardware')){if(method==='PUT')inventory.config=JSON.parse(event.request.postData);body=inventory}
  else if(route.endsWith('/hardware/profiles'))body={profiles:[{id:'fixture-head',name:'4-camera setup · Head 1',cameras:headCameras,network_reference:[]}]};
  else if(route.endsWith('/heads/1/connect')){inventory.connected=Object.fromEntries(headCameras.map(item=>[item.id,cameraState(item)]));body=inventory}
  else if(route.endsWith('/heads/1/disconnect')){inventory.connected={};body=inventory}
  else if(route.endsWith('/heads/1/capture'))body={head:1,capture_id:'fixture-group',acquisition_mode:'sequential-test-snapshot',capture_span_ms:45,frames:headCameras.map(capturedFrame)};
  else if(route.endsWith('/heads/1/inspect')){
    assert.equal(JSON.parse(event.request.postData).engine,'station');
    assert.equal(++headInFlight,1,'Head inspection requests never overlap');
    const position=++headInspections;
    if(heldInspection?.position===position){heldInspection.arrived();await heldInspection.ready}
    if(failHeadInspection){responseCode=503;body={detail:'Fixture acquisition failed'}}
    else body={dataset_id:'fixture',sample_id:`fixture-head-${position}`,position,wt_index:1,category:'Hardware test',status:'NOK',defects:[],created_at:new Date().toISOString(),channels:headCameras.map(inspectedFrame)};
    headInFlight--;
  }
  else if(route.endsWith('/hardware/discover'))body={devices:[{serial:camera.serial,model:'Fixture camera',name:camera.name,transport:'GigE',ip:'',mac:''}]};
  else if(route.endsWith('/camera-1/connect')){inventory.connected[camera.id]={serial:camera.serial,connected:true,width:640,height:480,exposure_us:{value:100,min:1,max:10000,writable:true},gain:{value:0,min:0,max:48,writable:true}};body=inventory.connected[camera.id]}
  else if(route.endsWith('/camera-1/disconnect')){inventory.connected={};body={connected:false}}
  else if(route.endsWith('/camera-1/parameters')){body=inventory.connected[camera.id];const value=JSON.parse(event.request.postData);if(value.exposure_us!==undefined)body.exposure_us.value=value.exposure_us;if(value.gain!==undefined)body.gain.value=value.gain}
  else if(route.endsWith('/camera-1/capture'))body={camera_id:camera.id,serial:camera.serial,channel:'n',width:640,height:480,pixel_format:'Mono8',captured_at:new Date().toISOString(),sequence:++sequence};
  else if((route.includes('/hardware/cameras/')&&route.endsWith('/preview'))||route==='/api/image')binary=true;
  else if(route.endsWith('/camera-1/inspect')){assert.equal(JSON.parse(event.request.postData).engine,'ml');body={dataset_id:'fixture',sample_id:'fixture',position:1,wt_index:1,category:'Hardware test',status:'NOK',defects:[],created_at:new Date().toISOString(),channels:[{channel:'n',image_path:'fixture',status:'NOK',defects:[],measurements:{width_px:640,height_px:480,inspection_scope:'available-illumination-test'},engine:'fixture-ml',elapsed_ms:12.4}]}}
  else if(route.endsWith('/system/mode')){stationMode=JSON.parse(event.request.postData).mode;body={mode:stationMode}}
  else if(modeDataset&&route.endsWith('/datasets'))body=[{id:'mode-fixture',name:'Uploaded fixture',created_at:new Date().toISOString(),source_type:'upload',sample_count:1,image_count:1,channels:{h:1},categories:{fixture:1}}];
  else if(modeDataset&&route.endsWith('/datasets/mode-fixture/samples'))body={total:1,items:[{id:'mode-lens',base_name:'Lens',position:1,wt_index:1,category:'fixture',metadata:{},images:{h:{channel:'h',filename:'lens.h.bmp',relative_path:'lens.h.bmp',absolute_path:'fixture'}}}]};
  else if(modeDataset&&route.endsWith('/results/mode-fixture'))body={items:[]};
  else if(modeDataset&&route.endsWith('/inspection-runs/mode-fixture')){
    body={items:modeJob?.finished_at?[{...modeJob,resumable:modeJob.status==='cancelled'}]:[]};
  }
  else if(route.endsWith('/datasets/from-path')&&process.argv.includes('--mode-only')){
    loadedPath=JSON.parse(event.request.postData).path;
    body={id:'mode-fixture',sample_count:1};
  }
  else if(modeDataset&&route.endsWith('/inspect/mode-fixture/run')){
    resumedRun=new URL(event.request.url).searchParams.get('resume')||'';
    modeJob={id:'mode-job',dataset_id:'mode-fixture',status:'running',total:1,completed:0,started_at:new Date().toISOString(),finished_at:null,summary:{}};
    modeSequence++;body=modeJob;
    if(resumedRun)setTimeout(()=>{modeJob={...modeJob,status:'completed',completed:1,finished_at:new Date().toISOString()};modeSequence++;},300);
  }
  else if(route.endsWith('/jobs/mode-job/cancel')){
    modeJob={...modeJob,status:'cancelled'};
    modeSequence++;body=modeJob;
    setTimeout(()=>{modeJob={...modeJob,finished_at:new Date().toISOString()};modeSequence++;},800);
  }
  else if(route.endsWith('/hardware/automatic')){assert.equal(method,'GET','Mode changes must not start cameras');body={status:'idle',mode:stationMode,completed:0,head:null,error:null}}
  else if(route.endsWith('/system/info'))body={app:'Fixture',version:'3',mode:stationMode,bridge:'fixture-offline',settings:config,session:{username:'fixture',role,logged_in:true}};
  else if(route.endsWith('/system/settings')){if(method==='PUT')Object.assign(config,JSON.parse(event.request.postData));body=config}
  else if(route.endsWith('/auth/activity'))body={logged_in:true,remaining_seconds:method==='POST'?1800:idleSeconds};
  else if(route.endsWith('/system/provenance'))body={backend_api_version:'1.0.0',source_revision:'fixture-revision',halcon_runtime_version:'fixture-runtime',stages:[{stage:'rule-based',selected:true,configured:'DSM_BV.hdev',configuration_id:'fixture-config',loaded:true,last_completed_inspection:null}]};
  else if(route.endsWith('/system/version'))body={software_version:'6.0.0',library_version:'fixture-bridge',parameter_versions:{}};
  else if(route.endsWith('/camera-1/pfs')&&method==='POST')body={preview_id:'fixture',serial:camera.serial,model:'Fixture camera',changes:{gain:{previous:0,requested:7}},applied:new URL(event.request.url).searchParams.get('apply')==='true',readback:{gain:7},skipped_features:['GevCurrentIPAddress']};
  else if(route.endsWith('/inspection-recipes/snapshot')&&method==='POST'){const value={...JSON.parse(event.request.postData),id:'fixture-recipe',created_at:new Date().toISOString(),created_by:'fixture'};recipes.push(value);body=value}
  else if(route.endsWith('/inspection-recipes/fixture-recipe/preview'))body={current_order:['detection'],current_policy:'all',recipe_order:recipes[0].pipeline.inspection_pipeline,recipe_policy:recipes[0].pipeline.pipeline_execution,models:{},cameras:[]};
  else if(route.endsWith('/config/inspection-recipes')){
    if(method==='POST'){const value={...JSON.parse(event.request.postData),id:'fixture-recipe',created_at:new Date().toISOString(),created_by:'fixture'};recipes.push(value);body=value}else{recipeReads++;body={recipes,maximum:100}}
  }
  else if(route.endsWith('/inspection-recipes/fixture-recipe/activate')){Object.assign(config,recipes[0].pipeline);body=config}
  else if(route.endsWith('/inspection-recipes/fixture-recipe')&&method==='DELETE'){recipes.splice(0);body={deleted:'fixture-recipe'}}
  else if(route.endsWith('/diagnostics/status'))body=diagnostics;
  else if(route.endsWith('/diagnostics/storage/check'))body={checked_at:new Date().toISOString(),storage:diagnostics.storage.map(row=>({...row,write_tested:true}))};
  else if(route.endsWith('/diagnostics/recording/retry'))body={retried_lenses:1,pending_lenses:3,failed_lenses:0};
  else if(route.endsWith('/auth/password')){const value=JSON.parse(event.request.postData);assert.equal(value.current_password,'Fixture1!');assert.equal(value.new_password,'ChangedPass2!');body={changed:true}}
  else if(route.endsWith('/inspection-history')){
    const rejected=new URL(event.request.url).searchParams.get('status')==='NOK';
    body={items:[{dataset_id:'fixture',sample_id:'lens-fixture-1',created_at:new Date().toISOString(),wt_index:1,position:1,status:rejected?'NOK':'OK',defect_names:rejected?['NonCircular']:[],engines:['detection'],elapsed_ms:25.2}],total:1,limit:50,offset:0,summary:{inspected:1,ok:rejected?0:1,nok:rejected?1:0,warn:0,defect_counts:rejected?{NonCircular:1}:{},invalid_rows:0,pending_rows:0,unreadable_files:0}};
  }
  else if(route.endsWith('/maintenance/backup/validate'))body={valid:true,format:'bv4cam-metadata-backup-v1',created_at:new Date().toISOString(),file_count:8,total_bytes:8192,contains_accounts:true,contains_history:true,restorable:false,exclusions:['raw images','licences'],warnings:['No files were restored.']};
  else if(route.endsWith('/maintenance/retention'))body={mode:'preview-only',older_than_days:30,cutoff:new Date().toISOString(),eligible:[{dataset_id:'old-fixture',created_at:'2026-01-01T00:00:00Z',sample_count:16,image_count:64,result_count:16,managed_bytes:1024,external_inputs_retained:true}],dataset_count:1,managed_bytes:1024,warnings:['No files were deleted.'],invalid_catalogs:0};
  else if(route==='/api/ui-config/access')body={canCustomize:false,loggedIn:true,role};
  else if(route==='/api/ui-config')body={manualSkeleton:true,theme:'graphite'};
  else if(route.endsWith('/inspection/live'))body={type:'snapshot',stream_id:'fixture',sequence:modeSequence,current_job_id:modeJob?.id||null,job:modeJob,results:[]};
  else if(route.endsWith('/datasets')||route.endsWith('/system/capabilities'))body=[];
  else if(route.endsWith('/logs'))body={items:[]};
  else if(route.endsWith('/config/image-filters'))body={error_classes:[]};
  else if(route.endsWith('/config/status-symbol-legend'))body={statuses:[],defects:[]};
  else if(route.endsWith('/storage/state'))body={active:false,saved_lenses:0,saved_images:0,event_count:0,position_counts:{},error_counts:{}};
  else if(route.endsWith('/auth/current'))body={username:'fixture',role,logged_in:true};
  else if(route.endsWith('/setup/focus/cameras'))body={config:{cameras:inventory.config.cameras},connected:inventory.connected};
  else if(route.endsWith('/setup/focus-config'))body={limits:[],valid:true};
  else if(route.endsWith('/setup/focus/live/1')){
    focusCaptures++;
    const selected=JSON.parse(event.request.postData).camera_id;
    const cameras=selected?headCameras.filter(item=>item.id===selected):headCameras;
    body={frames:cameras.map(capturedFrame),results:cameras.map(item=>({channel:item.channel,tab:'general',status:'green',metrics:[]}))};
  }
  await tab.send('Fetch.fulfillRequest',{requestId:event.requestId,responseCode,responseHeaders:[{name:'Content-Type',value:binary?'image/png':'application/json'}],body:binary?image:Buffer.from(JSON.stringify(body)).toString('base64')});
}
async function appearance(theme,classic){await evaluate(`(()=>{const prefs=JSON.parse(localStorage.getItem('lens-ui-prefs-v13')||'{}');prefs.theme=${JSON.stringify(theme)};prefs.manualSkeleton=${classic};for(const key of ['customBg','customPanel','customHeader','customButton','customBorder','customText','customAccent'])prefs[key]='';prefs.componentStyles={};prefs.layerGradients={};prefs.themeProfiles={};window.dispatchEvent(new StorageEvent('storage',{key:'lens-ui-prefs-v13',newValue:JSON.stringify(prefs)}));})()`);await delay(200)}
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  image=(await sharp({create:{width:640,height:480,channels:3,background:'#808080'}}).png().toBuffer()).toString('base64');
  chrome=spawn(process.env.CHROME_BINARY||'/usr/bin/google-chrome',['--headless=new',...(process.platform==='win32'?[]:['--no-sandbox']),'--disable-gpu','--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'],{stdio:'ignore'});
  let port;for(let i=0;i<100;i++){try{port=Number(fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split('\n')[0]);break}catch{await delay(100)}}
  assert(port,'Owned Chrome fixture started');const version=await fetch(`http://127.0.0.1:${port}/json/version`).then(r=>r.json());browser=connect(version.webSocketDebuggerUrl);await browser.ready;
  const {targetId}=await browser.send('Target.createTarget',{url:'about:blank'});const targets=await fetch(`http://127.0.0.1:${port}/json`).then(r=>r.json());tab=connect(targets.find(item=>item.id===targetId).webSocketDebuggerUrl);await tab.ready;
  tab.on('Runtime.exceptionThrown',value=>errors.push(value.exceptionDetails.exception?.description||value.exceptionDetails.text));
  tab.on('Fetch.requestPaused',event=>fixture(event).catch(error=>errors.push(String(error))));
  await tab.send('Runtime.enable');await tab.send('Page.enable');await tab.send('Fetch.enable',{patterns:[{urlPattern:'*/api/*'}]});
  await tab.send('Page.addScriptToEvaluateOnNewDocument',{source:`const NativeWebSocket=window.WebSocket;window.WebSocket=class extends EventTarget{static OPEN=1;static CLOSED=3;constructor(url,protocols){super();if(!String(url).endsWith('/ws/inspection'))return new NativeWebSocket(url,protocols);this.readyState=3}close(){}send(){}}`});
  await tab.send('Emulation.setDeviceMetricsOverride',{width:1366,height:768,deviceScaleFactor:1,mobile:false});
  if(process.argv.includes('--remaining-features')){
    inventory={...inventory,config:{...inventory.config,cameras:headCameras},connected:Object.fromEntries(headCameras.map(item=>[item.id,cameraState(item)]))};
    await tab.send('Page.navigate',{url:`${base}/?bv-test=1`});
    await waitFor(`document.querySelector('[aria-label="Snap"]')?.disabled===false`,'BV Test connected head');
    await click('Snap','.bvTestHardware');
    await waitFor(`document.querySelector('.bvTestProgressText')?.textContent.includes('4 / 4')`,'BV Test four-frame capture');
    await click('Grab','.bvTestHardware');
    await waitFor(`document.querySelector('.bvTestEvaluate')?.disabled&&document.querySelector('[aria-label="Stop grab"]')`,'Evaluate disabled while grabbing');
    await click('Stop grab','.bvTestHardware');
    await waitFor(`document.querySelector('.bvTestEvaluate')?.disabled===false`,'Evaluate restored after Grab');
    assert(mutations.every(item=>item.route.endsWith('/heads/1/capture')),'BV Test previews neither evaluate nor upload');
    for(const classic of [true,false])for(const theme of ['graphite','premium-white']){
      await appearance(theme,classic);
      assert(await evaluate(`(()=>{const modal=document.querySelector('.bvTestWindow');return modal.clientWidth>=modal.scrollWidth-1&&document.querySelector('.bvTestHardware').getBoundingClientRect().width>0})()`));
    }
    await evaluate(`document.querySelector('.bvTestDone').click()`);
    idleSeconds=18;
    await waitFor(`document.querySelector('.idleSessionNotice')?.textContent.includes('expires')`,'per-client idle warning');
    idleSeconds=1800;
    await evaluate(`window.dispatchEvent(new Event('lens-open-info'))`);
    await waitFor(`document.querySelector('.infoProvenance')?.textContent.includes('fixture-runtime')`,'reported runtime provenance');
    await tab.send('Page.navigate',{url:`${base}/?settings=1`});
    await waitFor(`document.querySelector('.settingsManualTabs')`,'Settings open');
    await click('Hardware','.settingsManualTabs');
    await waitFor(`document.querySelector('.hardwareControlHeading')?.textContent.includes('Connected')&&document.querySelector('.hardwareCaptureMode')?.textContent.includes('4/4 connected')`,'Hardware controls and inventory');
    await click('Single camera','.hardwareCaptureMode');
    await waitFor(`document.querySelector('.hardwarePfs summary')`,'native PFS controls');
    await evaluate(`(()=>{document.querySelector('.hardwarePfs').open=true;const files=new DataTransfer();files.items.add(new File(['fixture'],'camera.pfs'));const input=document.querySelector('.hardwarePfs input');input.files=files.files;input.dispatchEvent(new Event('change',{bubbles:true}))})()`);
    await waitFor(`document.querySelector('.hardwarePfs').textContent.includes('gain: 0')`,'PFS preview difference');
    await click('Apply temporary settings','.hardwarePfs');
    await waitFor(`document.querySelector('.hardwarePfs').textContent.includes('Readback 7')`,'PFS readback');
    assert.deepEqual(errors,[]);
    console.log('Remaining features UI passed: BV Test Snap/Grab and layout variants, idle warning, runtime provenance, and PFS preview/application/readback.');
    return;
  }
  await tab.send('Page.navigate',{url:`${base}/?settings=1`});
  await waitFor(`document.querySelector('.settingsManualTabs')`,'settings dialog');
  if(process.argv.includes('--mode-only')){
    await click('Inspection model','.settingsManualTabs');
    await evaluate(`document.querySelector('[aria-label="Enable Classification"]').click()`);
    await click('Switch to Automatic','.settingsContext');
    await waitFor(`document.querySelector('.settingsFooter').textContent.includes('Apply your changes')`,'unsaved changes explained');
    assert.equal(stationMode,'SETUP');
    await click('Apply','.settingsFooter');await waitFor(`document.querySelector('.settingsFooter').textContent.includes('Settings applied and saved')`,'settings saved');
    await click('Switch to Automatic','.settingsContext');await waitFor(`document.querySelector('.settingsMode').textContent==='Automatic'`,'automatic enabled without cameras');
    await click('Cancel','.settingsFooter');
    for(const classic of [true,false]){
      await appearance('graphite',classic);
      await waitFor(`document.querySelector('[aria-label="Start cameras"]')`,'inspection mode control available');
      await evaluate(`(()=>{const buttons=[...document.querySelectorAll('button')];const button=buttons.find(item=>item.textContent.trim()==='Switch to Setup'||item.textContent.trim()==='Setup'&&item.classList.contains('dashboardSetupButton'));if(!button)throw Error('Setup action missing');button.click()})()`);
      await waitFor(`document.querySelector('[aria-label="Switch to Automatic"]')`,'returned to setup');
      await evaluate(`document.querySelector('[aria-label="Switch to Automatic"]').click()`);
      await waitFor(`document.querySelector('[aria-label="Start cameras"]')`,'returned to automatic');
    }
    assert(!mutations.some(item=>item.route.endsWith('/hardware/automatic')),'Mode switching never triggers cameras');assert.deepEqual(errors,[]);
    modeDataset=true;await tab.send('Page.navigate',{url:base});
    await waitFor(`document.querySelector('[aria-label="Inspect dataset"]')`,'loaded dataset inspection action');await evaluate(`document.querySelector('[aria-label="Inspect dataset"]').click()`);
    await waitFor(`document.querySelector('[aria-label="Stop inspection"]')?.disabled===false`,'running dataset can be stopped from the same control');
    await evaluate(`document.querySelector('[aria-label="Stop inspection"]').click()`);
    await waitFor(`document.querySelector('[aria-label="Stopping inspection"]')?.disabled===true`,'current lens is draining');
    await waitFor(`document.querySelector('[aria-label="Resume inspection"]')?.disabled===false`,'inspection can resume after the current lens finishes');
    await click('Runs','.inspectionModeActions');
    await waitFor(`!document.querySelector('.filterPicker-runs button:disabled')&&document.querySelector('.filterPicker-runs').textContent.includes('Reinspect dataset')`,'stopped run offers an independent reinspection');
    await click('Close','.filterPicker-runs footer');
    await evaluate(`document.querySelector('[aria-label="Resume inspection"]').click()`);
    await waitFor(`document.querySelector('[aria-label="Reinspect dataset"]')?.disabled===false`,'completed run offers a fresh reinspection');
    assert.equal(resumedRun,'mode-job');
    await click('Runs','.inspectionModeActions');
    await waitFor(`document.querySelector('.filterPicker-runs a[download]')?.href.includes('/mode-job/results')`,'completed run results are downloadable');
    await click('Close','.filterPicker-runs footer');
    assert.equal(mutations.filter(item=>item.route.endsWith('/jobs/mode-job/cancel')).length,1);
    assert.equal(await evaluate(`Array.from(document.querySelectorAll('.sharedClassicHeader button')).some(button=>button.textContent==='Dashboard')`),false);
    await click('Switch to Setup','.inspectionControlBlock');
    await waitFor(`document.querySelector('[aria-label="Switch to Automatic"]')`,'setup selected before importing');
    await click('Dataset','.sharedClassicHeader');
    await waitFor(`document.querySelector('#dataset-folder-path')`,'simplified dataset loader');
    const fileUrl='file:///D:/Vision%20Data/Lot%201';
    await evaluate(`(()=>{const field=document.querySelector('#dataset-folder-path');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(field,${JSON.stringify(fileUrl)});field.dispatchEvent(new Event('input',{bubbles:true}));})()`);
    await evaluate(`document.querySelector('.datasetImportDialog form').requestSubmit()`);
    await waitFor(`!document.querySelector('.datasetImportDialog')`,'file URL loaded');
    assert.equal(loadedPath,'D:\\Vision Data\\Lot 1');

    assert.equal(mutations.filter(item=>item.route.endsWith('/inspect/mode-fixture/run')).length,2);assert(!mutations.some(item=>item.route.endsWith('/hardware/automatic')));assert.deepEqual(errors,[]);
    console.log('PASS Setup/Automatic: unsaved edits protected, settings applied, camera-independent switch, Classic/Modern Inspection controls and uploaded dataset inference.');return;
  }
  if(process.argv.includes('--workstation-only')){
    role='Administrator';await evaluate(`window.dispatchEvent(new Event('lens-system-changed'))`);await waitFor(`document.querySelector('.settingsContext').textContent.includes('Administrator')`,'admin refreshed');
    await click('Workstation','.settingsManualTabs');await waitFor(`document.querySelector('.workstationRecipeForm')`,'recipe tools');
    const input=async(selector,value)=>evaluate(`(()=>{const input=document.querySelector(${JSON.stringify(selector)});Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,${JSON.stringify(value)});input.dispatchEvent(new Event('input',{bubbles:true}));})()`);
    await input('.workstationRecipeForm input','Production check');await click('Save current','.workstationTools');await waitFor(`document.querySelector('.workstationRecipe h4')?.textContent==='Production check'`,'recipe saved');
    await click('Preview','.workstationTools');await waitFor(`document.querySelector('.workstationDeleteConfirm')`,'recipe differences');await click('Activate recipe','.workstationTools');await waitFor(`document.querySelector('.workstationStatus').textContent.includes('activated')`,'recipe activated');assert.deepEqual(config.inspection_pipeline,['detection']);
    await click('Health & storage','.workstationToolTabs');await waitFor(`document.querySelector('.workstationMetrics')`,'diagnostics loaded');
    await click('Models','.workstationDetailTabs');
    assert.equal(await evaluate(`document.querySelectorAll('.workstationModelHealth article').length`),3);
    await click('Storage','.workstationDetailTabs');await click('Test write access','.workstationTools');await waitFor(`document.querySelector('.workstationTools').textContent.includes('Write checks passed')`,'storage validated');
    await click('Overview','.workstationDetailTabs');await click('Retry failed recordings','.workstationTools');await waitFor(`document.querySelector('.workstationTools').textContent.includes('queued for retry')`,'recordings retried');
    await click('Retention','.workstationDetailTabs');await click('Preview older data','.workstationTools');await waitFor(`document.querySelector('.workstationRetentionItems')?.textContent.includes('old-fixture')`,'retention preview');
    for(const classic of [true,false])for(const theme of ['graphite','premium-white']){
      await appearance(theme,classic);
      for(const [width,height] of [[1920,1080],[1366,768],[1280,720]]){
        await tab.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await delay(120);
        const metrics=await evaluate(`(()=>{const p=document.querySelector('.workstationTools'),d=document.querySelector('.settingsManualWindow');return {horizontal:document.documentElement.scrollWidth>innerWidth||p.scrollWidth>p.clientWidth+1,footerInside:d.querySelector('footer').getBoundingClientRect().bottom<=d.getBoundingClientRect().bottom+1}})()`);
        assert(!metrics.horizontal,`${theme}/${classic}/${width} no horizontal overflow`);assert(metrics.footerInside,'Settings footer remains visible');
        if(width===1366){const shot=await tab.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,`workstation-${classic?'classic':'modern'}-${theme}.png`),Buffer.from(shot.data,'base64'))}
      }
    }
    await click('History & reports','.workstationToolTabs');await waitFor(`document.querySelector('.workstationHistoryTable tbody tr')`,'history loaded');
    await click('Filters','.workstationDetailTabs');
    await evaluate(`(()=>{const select=document.querySelector('.workstationHistoryFilters select');Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(select,'NOK');select.dispatchEvent(new Event('change',{bubbles:true}));})()`);await click('Search','.workstationTools');await waitFor(`document.querySelector('.workstationHistoryTable').textContent.includes('NonCircular')`,'filtered history');
    assert.equal(await evaluate(`document.querySelector('.workstationHistoryTable tbody tr .workstationBadge').textContent`),'NOK');
    await click('Metadata backup','.workstationToolTabs');await waitFor(`document.querySelector('.workstationBackupActions')`,'backup controls');
    await evaluate(`(()=>{const transfer=new DataTransfer();transfer.items.add(new File(['fixture'],'backup.zip',{type:'application/zip'}));const input=document.querySelector('.workstationBackupActions input[type=file]');input.files=transfer.files;input.dispatchEvent(new Event('change',{bubbles:true}));})()`);await waitFor(`document.querySelector('.workstationBackupValidation')`,'backup validated');
    await click('My password','.workstationToolTabs');await input('input[autocomplete="current-password"]','Fixture1!');const fields=await evaluate(`document.querySelectorAll('input[autocomplete="new-password"]').length`);assert.equal(fields,2);
    await input('input[autocomplete="new-password"]','ChangedPass2!');
    await evaluate(`(()=>{const fields=document.querySelectorAll('input[autocomplete="new-password"]');const input=fields[1];Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'ChangedPass2!');input.dispatchEvent(new Event('input',{bubbles:true}));})()`);
    await click('Change password','.workstationTools');await waitFor(`document.querySelector('.workstationStatus').textContent.includes('Password changed')`,'password change acknowledged');
    assert.equal(await evaluate(`document.querySelector('input[autocomplete="current-password"]').value`),'');
    const readsBeforeOperator=recipeReads;role='Operator';await evaluate(`window.dispatchEvent(new Event('lens-system-changed'))`);await waitFor(`document.querySelector('.settingsContext').textContent.includes('Operator')`,'operator refreshed');
    await click('General & storage','.settingsManualTabs');await click('Workstation','.settingsManualTabs');await waitFor(`document.querySelector('.workstationMetrics')`,'operator diagnostics');
    assert(await evaluate(`[...document.querySelectorAll('.workstationToolTabs button')].find(button=>button.textContent==='Pipeline recipes').disabled`),'Operator recipe tab is disabled');assert.equal(recipeReads,readsBeforeOperator,'Operator does not request privileged recipe list');
    assert.deepEqual(errors,[]);console.log('PASS workstation UI: recipes, activation, diagnostics, storage check, recording retry, history filters, backup validation, password change, both layouts/themes at 720p/768p/1080p.');return;
  }
  if(process.argv.includes('--pipeline-only')){
    await click('Inspection model','.settingsManualTabs');
    for(const name of ['Enable Classification','Enable Rule-based'])await evaluate(`document.querySelector('[aria-label="${name}"]').click()`);
    await evaluate(`document.querySelector('[aria-label="Move classification earlier"]').click()`);
    await evaluate(`(()=>{const select=document.querySelector('[aria-label="Pipeline execution"]');Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(select,'filter');select.dispatchEvent(new Event('change',{bubbles:true}))})()`);
    await click('Apply','.settingsFooter');await waitFor(`document.querySelector('.settingsFooter').textContent.includes('Settings applied and saved')`,'pipeline saved');
    assert.deepEqual(config.inspection_pipeline,['classification','detection','rule-based']);assert.equal(config.pipeline_execution,'filter');
    for(const theme of ['graphite','premium-white']){await appearance(theme,true);const shot=await tab.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,`pipeline-${theme}.png`),Buffer.from(shot.data,'base64'))}
    await evaluate(`document.querySelector('[aria-label="Enable ML detection"]').click()`);
    await click('Apply','.settingsFooter');await waitFor(`document.querySelector('.settingsFooter').textContent.includes('Settings applied and saved')`,'two stages saved');assert.deepEqual(config.inspection_pipeline,['classification','rule-based']);
    await evaluate(`document.querySelector('[aria-label="Enable Rule-based"]').click()`);
    await click('Apply','.settingsFooter');await waitFor(`document.querySelector('.settingsFooter').textContent.includes('Settings applied and saved')`,'single stage saved');assert.deepEqual(config.inspection_pipeline,['classification']);
    assert(await evaluate(`document.querySelector('[aria-label="Enable Classification"]').disabled`),'At least one model must remain selected');
    await click('Cancel','.settingsFooter');await evaluate(`window.dispatchEvent(new Event('lens-open-settings'))`);await waitFor(`document.querySelector('.settingsManualTabs')`,'settings reopened');await click('Inspection model','.settingsManualTabs');
    assert.equal(await evaluate(`document.querySelectorAll('.settingsPipeline li').length`),1);assert.deepEqual(errors,[]);
    console.log('PASS pipeline UI: choose one/two/three models, reorder, filter mode, save/reopen and dark/light previews.');return;
  }
  await click('Hardware','.settingsManualTabs');
  await waitFor(`document.querySelector('.hardwareControlHeading')`,'assigned camera');
  await click('Discover');await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('discovered')`,'discovery');
  await click('Connect');await waitFor(`document.querySelector('.hardwareControlHeading').textContent.includes('Connected')`,'connected state');
  await click('Snap');await waitFor(`document.querySelector('.hardwarePreview img')?.naturalWidth===640`,'full image preview');
  assert(!mutations.some(item=>item.route.endsWith('/inspect')),'Preview does not run inference');
  await click('Snap & inspect');await waitFor(`document.querySelector('.hardwareVerdict')?.textContent==='NOK'`,'single illumination inspection');
  await waitFor(`document.querySelector('.hardwarePreview img')?.complete&&document.querySelector('.hardwarePreview img')?.naturalWidth===640`,'inspected source image decoded');
  for(const classic of [true,false])for(const theme of ['graphite','premium-white']){
    await appearance(theme,classic);
    for(const [width,height] of [[1920,1080],[1366,768],[1280,720]]){
      await tab.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await delay(200);
      const metrics=await evaluate(`(()=>{const p=document.querySelector('.hardwarePanel'),window=document.querySelector('.settingsManualWindow'),preview=document.querySelector('.hardwarePreview'),controls=document.querySelector('.hardwareControls'),img=preview.querySelector('img');return {horizontal:document.documentElement.scrollWidth>innerWidth||p.scrollWidth>p.clientWidth+1,preview:preview.getBoundingClientRect().height,footerInside:window.querySelector('footer').getBoundingClientRect().bottom<=window.getBoundingClientRect().bottom+1,fit:getComputedStyle(img).objectFit,imageWidth:img.getBoundingClientRect().width,imageHeight:img.getBoundingClientRect().height,naturalWidth:img.naturalWidth,controlsScroll:controls.scrollHeight-controls.clientHeight}})()`);
      assert(!metrics.horizontal,`${theme}/${classic}/${width}: no horizontal overflow`);assert(metrics.footerInside,'Footer remains inside popup');assert(metrics.preview>=120,'Preview retains useful height');assert.equal(metrics.fit,'contain');assert.equal(metrics.naturalWidth,640);assert(metrics.imageWidth>100&&metrics.imageHeight>100,'Decoded image has visible geometry');
      if(width===1366){const shot=await tab.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,`hardware-${classic?'classic':'modern'}-${theme}.png`),Buffer.from(shot.data,'base64'));console.log(theme,classic?'Classic':'Modern',metrics)}
    }
  }
  await click('Disconnect');await waitFor(`document.querySelector('.hardwareControlHeading').textContent.includes('Not connected')`,'disconnected');
  await click('Load 4-camera setup');await waitFor(`document.querySelectorAll('.hardwareCameraStrip button').length===4`,'four-camera draft');
  assert.equal(inventory.config.cameras.length,1,'Preset changes draft only');
  await click('Save assignments');await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('saved')`,'four-camera mapping saved');
  assert.deepEqual(Object.fromEntries(inventory.config.cameras.map(item=>[item.serial,item.channel])),{'25510735':'n','25502117':'h','25634402':'p','25502118':'d'});
  await click('Connect head');await waitFor(`document.querySelector('.hardwareCaptureMode').textContent.includes('4/4 connected')`,'head connected');
  await click('Snap head');await waitFor(`document.querySelectorAll('.hardwarePreviewGroup img').length===4&&[...document.querySelectorAll('.hardwarePreviewGroup img')].every(img=>img.complete&&img.naturalWidth===640)`,'four actual previews');
  assert(!mutations.some(item=>item.route.endsWith('/heads/1/inspect')),'Head preview does not inspect');
  await click('Inspect head');await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('one lens')`,'one-lens inspection');
  await waitFor(`document.querySelectorAll('.hardwarePreviewGroup img').length===4&&[...document.querySelectorAll('.hardwarePreviewGroup img')].every(img=>img.complete&&img.naturalWidth===640)`,'inspected group decoded');
  assert.equal(mutations.filter(item=>item.route.endsWith('/heads/1/inspect')).length,1);
  for(const classic of [true,false])for(const theme of ['graphite','premium-white']){
    await appearance(theme,classic);
    for(const [width,height] of [[1920,1080],[1366,768],[1280,720]]){
      await tab.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await delay(200);
      const metrics=await evaluate(`(()=>{const panel=document.querySelector('.hardwarePanel'),controls=document.querySelector('.hardwareControls'),dialog=document.querySelector('.settingsManualWindow');return {overflow:panel.scrollWidth>panel.clientWidth+1||document.documentElement.scrollWidth>innerWidth,controlsScroll:controls.scrollHeight-controls.clientHeight,footerInside:dialog.querySelector('footer').getBoundingClientRect().bottom<=dialog.getBoundingClientRect().bottom+1,images:[...document.querySelectorAll('.hardwarePreviewGroup img')].map(img=>({fit:getComputedStyle(img).objectFit,width:img.getBoundingClientRect().width,height:img.getBoundingClientRect().height,natural:img.naturalWidth}))}})()`);
      assert(!metrics.overflow,`${theme}/${classic}/${width}: group has no horizontal overflow`);assert(metrics.footerInside,'Group footer remains inside popup');assert.equal(metrics.images.length,4);assert(metrics.controlsScroll<=1,'Group controls fit without a scrollbar');
      for(const img of metrics.images){assert.equal(img.fit,'contain');assert.equal(img.natural,640);assert(img.width>100&&img.height>=50,'All four previews remain visible')}
      if(width===1366){const shot=await tab.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,`hardware-head-${classic?'classic':'modern'}-${theme}.png`),Buffer.from(shot.data,'base64'));console.log('Head preview',theme,classic?'Classic':'Modern',metrics)}
    }
  }
  const third=pauseHeadInspection(headInspections+3);
  await click('Inspect in loop');
  await third.started;
  await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('2 completed')`,'loop progress');
  assert.equal(await evaluate(`document.querySelectorAll('.hardwarePreviewGroup img').length`),4,'Last completed set stays visible during the next inspection');
  await click('Stop loop');
  await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('Stopping after')`,'stop waits for current inspection');
  third.release();
  await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('3 inspection(s) completed')`,'loop drained');
  assert.equal(headInspections,4,'No inspection starts after Stop');
  failHeadInspection=true;
  await click('Inspect in loop');
  await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('Fixture acquisition failed')`,'loop shows the first acquisition error');
  assert.equal(headInspections,5,'A failed inspection ends the loop');
  failHeadInspection=false;
  const leaving=pauseHeadInspection(headInspections+1);
  await click('Inspect in loop');
  await leaving.started;
  await click('General & storage','.settingsManualTabs');
  await waitFor(`!document.querySelector('.hardwarePanel')`,'hardware panel closed');
  leaving.release();
  await click('Hardware','.settingsManualTabs');
  await waitFor(`document.querySelector('.hardwareCaptureMode')?.textContent.includes('4/4 connected')`,'hardware panel reopened');
  assert.equal(headInspections,6,'Leaving Hardware prevents another inspection');
  await click('Disconnect head');await waitFor(`document.querySelector('.hardwareCaptureMode').textContent.includes('0/4 connected')`,'head disconnected');
  await click('Controllers');await click('Add device');await click('Save assignments');await waitFor(`document.querySelector('.hardwareMessage').textContent.includes('saved')`,'controller inventory persistence');assert.equal(inventory.config.peripherals.length,1);assert(!inventory.config.peripherals[0].enabled);
  await click('Close','.settingsFooter');
  await evaluate(`window.dispatchEvent(new Event('lens-open-focus'))`);
  await waitFor(`document.querySelector('.focusWorkbench')`,'Focus Check popup');
  await waitFor(`[...document.querySelectorAll('.focusWorkbench button')].some(button=>button.textContent.trim()==='Connect head'&&!button.disabled)`,'Focus configuration loaded');
  await click('Connect head','.focusWorkbench');
  await waitFor(`[...document.querySelectorAll('.focusToolbar button')].some(button=>button.textContent.trim()==='Snap'&&!button.disabled)`,'Focus head ready');
  await click('Snap','.focusWorkbench');
  await waitFor(`document.querySelectorAll('.focusCameraGrid img').length===4&&[...document.querySelectorAll('.focusCameraGrid img')].every(img=>img.naturalWidth===640)`,'Focus live images');
  assert.equal(focusCaptures,1,'One focus snapshot uses one complete capture');
  for(const name of ['Camera System','General','Lens','Focus + Resolution','Lighting']){
    await waitFor(`[...document.querySelectorAll('.focusTabs button')].some(button=>button.textContent.trim().endsWith(${JSON.stringify(name)})&&!button.disabled)`,`${name} available`);
    await evaluate(`[...document.querySelectorAll('.focusTabs button')].find(button=>button.textContent.trim().endsWith(${JSON.stringify(name)})).click()`);
    await delay(100);
    const metrics=await evaluate(`(()=>{const panel=document.querySelector('.focusWorkbench');return {overflow:panel.scrollWidth>panel.clientWidth+1,footerInside:panel.querySelector('.focusFooter').getBoundingClientRect().bottom<=panel.getBoundingClientRect().bottom+1}})()`);
    assert(!metrics.overflow,`${name}: no horizontal overflow`);
    assert(metrics.footerInside,`${name}: footer remains visible`);
  }
  await evaluate(`document.querySelector('[aria-label="Close Focus Check"]').click()`);
  await waitFor(`!document.querySelector('.focusWorkbench')`,'Focus popup closed');
  console.log('Focus UI passed: connect head, four mocked live images, all five tabs and visible footer; no real camera requests.');
  assert.deepEqual(errors,[],'No browser runtime or fixture interception errors');
  console.log('Hardware UI passed: single-camera and four-camera commissioning, grouped inspection, loop start/stop and acquisition error, four appearance variants, 3 desktop sizes, controller inventory; every HTTP API request intercepted.');
})().catch(async error=>{console.error(error.stack||error);console.error('Browser errors:',errors.map(item=>item.slice(0,500)));if(tab){try{console.error(await evaluate(`({url:location.href,text:document.body.innerText.slice(0,1200)})`))}catch{}}process.exitCode=1}).finally(async()=>{if(tab)tab.close();if(browser){try{await browser.send('Browser.close')}catch{}browser.close()}if(chrome&&chrome.exitCode===null){const ended=new Promise(resolve=>chrome.once('exit',resolve));chrome.kill('SIGTERM');await ended}try{fs.rmSync(profile,{recursive:true,force:true,maxRetries:10,retryDelay:100})}catch{console.warn('Owned temporary Chrome profile retained while renderer exits:',profile)}});

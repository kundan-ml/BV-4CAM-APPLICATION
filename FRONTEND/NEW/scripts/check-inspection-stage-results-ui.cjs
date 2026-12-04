/* Isolated browser fixtures; all API requests are intercepted, no hardware/data writes. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const WebSocket=require('next/dist/compiled/ws');
const base=process.argv[2]||'http://127.0.0.1:3000';
const output=path.resolve(process.argv[3]||'../../build-cache/model-results-ui-qa');
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'model-results-ui-'));
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const errors=[];
const luminance=color=>{const rgb=color.match(/[\d.]+/g).slice(0,3).map(Number).map(value=>{const c=value/255;return c<=.04045?c/12.92:((c+.055)/1.055)**2.4});return rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722};
let chrome,browser,tab;
const channels=['h','d','n','p'];
const sample={id:'lens-1',position:1,wt_index:1,category:'Inspection',base_name:'Fixture_Position1',metadata:{},images:Object.fromEntries(channels.map(channel=>[channel,{channel,filename:`lens.${channel}.bmp`,relative_path:`lens.${channel}.bmp`,absolute_path:`/fixture/lens.${channel}.bmp`}]))};
const measurements={width_px:640,height_px:480,camera_count:4,pipeline_order:'detection,classification,rule-based',pipeline_execution:'filter',pipeline_executed:'detection',pipeline_skipped:'classification,rule-based',pipeline_wall_ms:15.4,detection_execution:'executed',detection_status:'NOK',detection_ms:13.5,detection_queue_ms:.4,detection_findings:1,detection_model:'detector.pt',detection_engine:'yolov8-fixture-v1',detection_device:'cpu',detection_configuration_sha256:'a'.repeat(64),classification_execution:'skipped',classification_skip_reason:'Stopped after detection returned NOK',classification_configured_model:'classifier.keras','rule-based_execution':'skipped','rule-based_skip_reason':'Stopped after detection returned NOK',pipeline_configuration_sha256:'b'.repeat(64)};
const result={dataset_id:'fixture',sample_id:sample.id,position:1,wt_index:1,category:'Inspection',status:'NOK',defects:[],created_at:'2026-12-04T00:00:00Z',channels:channels.map(channel=>({channel,image_path:'/fixture/lens.bmp',status:'NOK',defects:[],measurements,engine:'ordered-inspection-pipeline',elapsed_ms:15.4}))};
const snapshot={type:'snapshot',stream_id:'fixture',sequence:1,current_job_id:'fixture-job',job:{id:'fixture-job',dataset_id:'fixture',status:'completed',total:1,completed:1,current_sample_id:sample.id,summary:{OK:0,NOK:1,WARN:0}},results:[result]};
function connect(url){
  const ws=new WebSocket(url),pending=new Map(),events=new Map();let id=0;
  const ready=new Promise((resolve,reject)=>{ws.once('open',resolve);ws.once('error',reject)});
  ws.on('message',raw=>{const value=JSON.parse(String(raw));if(value.id){const call=pending.get(value.id);if(!call)return;pending.delete(value.id);value.error?call.reject(Error(value.error.message)):call.resolve(value.result)}else for(const callback of events.get(value.method)||[])callback(value.params)});
  return {ready,on(name,fn){events.set(name,[...(events.get(name)||[]),fn])},send(method,params={}){return new Promise((resolve,reject)=>{const serial=++id;pending.set(serial,{resolve,reject});ws.send(JSON.stringify({id:serial,method,params}))})},close(){ws.close()}};
}
async function evaluate(expression){const value=await tab.send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(value.exceptionDetails)throw Error(value.exceptionDetails.exception?.description||value.exceptionDetails.text);return value.result.value}
async function waitFor(expression,label){for(let i=0;i<250;i++){if(await evaluate(`Boolean(${expression})`))return;await delay(100)}throw Error(`Timed out: ${label}`)}
async function fixture(event){
  const url=new URL(event.request.url),route=url.pathname;
  assert(['GET','HEAD','OPTIONS'].includes(event.request.method)||route==='/api/ui-config','No inspection/account/storage mutations expected');
  let body={},contentType='application/json';
  if(route==='/api/image'){contentType='image/svg+xml';body='<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"><rect width="640" height="480" fill="black"/><circle cx="320" cy="240" r="190" fill="#777"/></svg>'}
  else if(route==='/api/ui-config/access')body={canCustomize:false,loggedIn:true,role:'Operator'};
  else if(route==='/api/ui-config')body={manualSkeleton:true,theme:'graphite'};
  else if(route.endsWith('/inspection/live'))body=snapshot;
  else if(route.endsWith('/auth/current'))body={username:'fixture',role:'Operator',logged_in:true};
  else if(route.endsWith('/system/info'))body={app:'Fixture',version:'3',mode:'SETUP',bridge:'Fixture',session:{username:'fixture',role:'Operator',logged_in:true},settings:{station_name:'Station 1',line_name:'Fixture',installation_name:'Fixture',station_index:1,wt_capacity:16,role:'Operator',channel_labels:{h:'Telecentric',d:'Dark Field',n:'Diffuse',p:'Phase Contrast'},image_format:'BMP'}};
  else if(route.endsWith('/datasets'))body=[{id:'fixture',name:'Fixture inspection',source_type:'upload',source_path:'/fixture',sample_count:1,image_count:4,categories:{Inspection:1},channels:{h:1,d:1,n:1,p:1},created_at:result.created_at}];
  else if(route.endsWith('/datasets/fixture/samples'))body={total:1,items:[sample]};
  else if(route.endsWith('/results/fixture'))body={items:[result]};
  else if(route.endsWith('/logs'))body={items:[]};
  else if(route.endsWith('/config/status-symbol-legend'))body={statuses:[],defects:[]};
  else if(route.endsWith('/config/image-filters'))body={positions:Array.from({length:16},(_,i)=>i+1),result_types:['OK','NOK','WARN'],error_classes:[],apply_to_display:false};
  else if(route.endsWith('/storage/state'))body={active:false,saved_lenses:0,saved_images:0,event_count:0,position_counts:{},error_counts:{},reason:'Fixture'};
  await tab.send('Fetch.fulfillRequest',{requestId:event.requestId,responseCode:200,responseHeaders:[{name:'Content-Type',value:contentType}],body:Buffer.from(typeof body==='string'?body:JSON.stringify(body)).toString('base64')});
}
async function appearance(theme,classic){await evaluate(`(()=>{const prefs=JSON.parse(localStorage.getItem('lens-ui-prefs-v13')||'{}');prefs.theme=${JSON.stringify(theme)};prefs.manualSkeleton=${classic};for(const key of ['customBg','customPanel','customHeader','customButton','customBorder','customText','customAccent'])prefs[key]='';prefs.componentStyles={};prefs.layerGradients={};prefs.themeProfiles={};window.dispatchEvent(new StorageEvent('storage',{key:'lens-ui-prefs-v13',newValue:JSON.stringify(prefs)}));})()`);await delay(200)}
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  chrome=spawn(process.env.CHROME_BINARY||'/usr/bin/google-chrome',['--headless=new',...(process.platform==='win32'?[]:['--no-sandbox']),'--disable-gpu','--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'],{stdio:'ignore'});
  let port;for(let i=0;i<100;i++){try{port=Number(fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split('\n')[0]);break}catch{await delay(100)}}
  assert(port,'Owned Chrome started');const version=await fetch(`http://127.0.0.1:${port}/json/version`).then(r=>r.json());browser=connect(version.webSocketDebuggerUrl);await browser.ready;
  const {targetId}=await browser.send('Target.createTarget',{url:'about:blank'});const targets=await fetch(`http://127.0.0.1:${port}/json`).then(r=>r.json());tab=connect(targets.find(item=>item.id===targetId).webSocketDebuggerUrl);await tab.ready;
  tab.on('Runtime.exceptionThrown',value=>errors.push(value.exceptionDetails.exception?.description||value.exceptionDetails.text));
  tab.on('Fetch.requestPaused',event=>fixture(event).catch(error=>{if(!/Invalid InterceptionId/.test(String(error)))errors.push(String(error))}));
  await tab.send('Runtime.enable');await tab.send('Page.enable');await tab.send('Fetch.enable',{patterns:[{urlPattern:'*/api/*'}]});
  await tab.send('Page.addScriptToEvaluateOnNewDocument',{source:`window.WebSocket=class extends EventTarget{static OPEN=1;static CLOSED=3;constructor(){super();this.readyState=3}close(){}send(){}};localStorage.setItem('lens-operation-mode','MANUAL');`});
  await tab.send('Emulation.setDeviceMetricsOverride',{width:1366,height:768,deviceScaleFactor:1,mobile:false});
  await tab.send('Page.navigate',{url:base});
  const trigger='[aria-label="Open inspection model results and timings"]';
  await waitFor(`document.querySelector(${JSON.stringify(trigger)})`,'Current Lens result action');
  for(const classic of [true,false])for(const theme of ['graphite','premium-white']){
    await appearance(theme,classic);
    for(const [width,height] of [[1920,1080],[1366,768],[1280,720]]){
      await tab.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await delay(120);
      const before=await evaluate(`(()=>{const p=document.querySelector(${JSON.stringify(classic?'.inspectionCurrentPanel':'.oakDetailsPanel')});return p.getBoundingClientRect().height})()`);
      await evaluate(`document.querySelector(${JSON.stringify(trigger)}).click()`);
      await waitFor(`document.querySelector('dialog[open] [aria-label="Inspection model results"]')`,'Model results dialog');
      const metrics=await evaluate(`(()=>{const d=document.querySelector('dialog[open]'),r=d.getBoundingClientRect(),p=document.querySelector(${JSON.stringify(classic?'.inspectionCurrentPanel':'.oakDetailsPanel')});return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,horizontal:d.scrollWidth>d.clientWidth+1,panel:p.getBoundingClientRect().height,text:d.innerText,stages:d.querySelectorAll('[data-state]').length,focus:d.contains(document.activeElement),titleColor:getComputedStyle(d.querySelector('h2')).color,background:getComputedStyle(d).backgroundColor}})()`);
      assert(metrics.left>=0&&metrics.right<=width+1&&metrics.top>=0&&metrics.bottom<=height+1,'Dialog fits screen');
      assert(!metrics.horizontal,'No dialog horizontal overflow');assert(Math.abs(metrics.panel-before)<.5,'Dashboard panel size is unchanged');assert.equal(metrics.stages,3);assert(metrics.focus,'Focus enters dialog');assert.match(metrics.text,/13.5 ms/);assert.match(metrics.text,/Skipped/);assert.match(metrics.text,/detector.pt/);
      const foreground=luminance(metrics.titleColor),background=luminance(metrics.background);assert((Math.max(foreground,background)+.05)/(Math.min(foreground,background)+.05)>=4.5,'Dialog title keeps readable contrast in both themes');
      if(width===1366){const shot=await tab.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,`model-results-${classic?'classic':'modern'}-${theme}.png`),Buffer.from(shot.data,'base64'))}
      await tab.send('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});await tab.send('Input.dispatchKeyEvent',{type:'keyUp',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
      await waitFor(`!document.querySelector('dialog[open]')`,'Escape closes model dialog');
      await waitFor(`document.activeElement.matches(${JSON.stringify(trigger)})`,'Focus returns to header action');
    }
  }
  await evaluate(`document.querySelector(${JSON.stringify(trigger)}).click()`);await waitFor(`document.querySelector('dialog[open]')`,'Reopened dialog');await evaluate(`document.querySelector('[aria-label="Close model results"]').click()`);await waitFor(`!document.querySelector('dialog[open]')`,'Close action');
  assert.deepEqual(errors,[]);console.log('PASS: model result dialog in Classic/Modern, dark/light, 720p/768p/1080p; trace data, unchanged dashboard geometry, focus and Escape. All APIs mocked.');
})().catch(async error=>{console.error(error.stack||error);console.error(errors);process.exitCode=1}).finally(async()=>{if(tab)tab.close();if(browser){try{await browser.send('Browser.close')}catch{}browser.close()}if(chrome&&chrome.exitCode===null){const ended=new Promise(resolve=>chrome.once('exit',resolve));chrome.kill('SIGTERM');await ended}try{fs.rmSync(profile,{recursive:true,force:true,maxRetries:10,retryDelay:100})}catch{console.warn('Owned Chrome profile retained while renderer exits:',profile)}});

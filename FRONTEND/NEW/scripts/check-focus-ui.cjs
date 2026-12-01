// Focus-only browser regression. Every API request is intercepted; no real hardware is accessed.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const WebSocket=require('next/dist/compiled/ws');
const sharp=require('sharp');
const base=process.argv[2]||'http://127.0.0.1:3107';
const output=path.resolve('../../build-cache/focus-redesign-qa');
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'focus-ui-'));
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const channels=['h','p','d','n'],names=['Telecentric Brightfield','Phase Contrast','Dark Field','Diffuse Brightfield'];
const cameras=channels.map((channel,i)=>({id:`camera-${i+1}`,head:1,channel,serial:`2551073${i}`,name:names[i],enabled:true}));
const saved={head_count:1,cameras:cameras.map(item=>({...item,display_name:item.name,mac_address:`00:30:53:00:00:0${item.id.slice(-1)}`,assigned:true,exposure_us:100,gain:0,black_level:0,width:640,height:480,offset_x:0,offset_y:0,line_debouncer_time_us:0,reverse_x:false,led_channel:1,current_a:.5,pulse_width_us:100}))};
const parameter=(value,min=0,max=10000)=>({value,min,max,writable:true});
const connection=item=>({serial:item.serial,connected:true,width:640,height:480,exposure_us:parameter(100,28),gain:parameter(0,0,48),parameters:{black_level:parameter(0,0,600),width:parameter(640,1,2448),height:parameter(480,1,2048),offset_x:parameter(0,0,2447),offset_y:parameter(0,0,2047),line_debouncer_time_us:parameter(0,0,100),reverse_x:parameter(0,0,1)}});
const inventory={config:{cameras,peripherals:[]},connected:{}};
let config={valid:true,limits:['brightness','contrast','focus_score','outer_circle_concentricity','outer_circle_diameter','outer_ring_roundness','middle_circle_resolution','vertical_cross_position','horizontal_cross_position','focus_jig_center','halo_concentricity'].map(key=>({key,label:key.replaceAll('_',' '),min_role:'Operator',enabled:true,acceptable_min:0,optimum_min:10,optimum_max:180,acceptable_max:255}))};
const result=(channel,tab)=>({channel,tab,status:'green',note:'Image measurements; calibrated jig measurements require the station adapter.',metrics:config.limits.filter(item=>['brightness','contrast','focus_score'].includes(item.key)).map(item=>({key:item.key,label:item.label,value:128,status:'green',optimum:[10,180],acceptable:[0,255]}))});
let chrome,client,browser,image,captures=0,uploads=0,packages=0;
const errors=[],writes=[];
function connect(url){
  const ws=new WebSocket(url),pending=new Map(),events=new Map();let id=0;
  const ready=new Promise((resolve,reject)=>{ws.once('open',resolve);ws.once('error',reject)});
  ws.on('message',raw=>{const item=JSON.parse(String(raw));if(item.id){const call=pending.get(item.id);pending.delete(item.id);if(call)item.error?call.reject(Error(item.error.message)):call.resolve(item.result)}else for(const callback of events.get(item.method)||[])callback(item.params)});
  return {ready,on(name,callback){events.set(name,[...(events.get(name)||[]),callback])},send(method,params={}){return new Promise((resolve,reject)=>{const serial=++id;pending.set(serial,{resolve,reject});ws.send(JSON.stringify({id:serial,method,params}))})},close(){ws.close()}};
}
async function evaluate(expression){const value=await client.send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(value.exceptionDetails)throw Error(value.exceptionDetails.exception?.description||value.exceptionDetails.text);return value.result.value}
async function waitFor(expression,label){for(let i=0;i<300;i++){if(await evaluate(`Boolean(${expression})`))return;await delay(100)}throw Error(`Timed out: ${label}`)}
async function click(text,scope='.focusWorkbench'){await evaluate(`(()=>{const b=[...document.querySelectorAll(${JSON.stringify(scope+' button')})].find(b=>b.textContent.trim()===${JSON.stringify(text)});if(!b||b.disabled)throw Error('Missing/disabled: '+${JSON.stringify(text)});b.click()})()`)}
async function change(selector,value){await evaluate(`(()=>{const input=document.querySelector(${JSON.stringify(selector)});if(!input||input.disabled)throw Error('Missing input');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,${JSON.stringify(value)});input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}))})()`)}
async function fixture(event){
  const route=new URL(event.request.url).pathname,method=event.request.method;
  let body={},binary=false;
  if(!['GET','HEAD','OPTIONS'].includes(method))writes.push({route,body:event.request.postData});
  if(route.endsWith('/setup/camera-system')){if(method==='PUT')Object.assign(saved,JSON.parse(event.request.postData));body=saved}
  else if(route.endsWith('/setup/focus-config')){if(method==='PUT')config={...config,...JSON.parse(event.request.postData)};body=config}
  else if(route.endsWith('/setup/focus/cameras')||route.endsWith('/hardware'))body=inventory;
  else if(route.endsWith('/heads/1/connect')){inventory.connected=Object.fromEntries(cameras.map(item=>[item.id,connection(item)]));body=inventory}
  else if(route.endsWith('/heads/1/disconnect')){inventory.connected={};body=inventory}
  else if(route.endsWith('/hardware/discover'))body={devices:cameras.map(item=>({...item,model:'Fixture',mac:'00:30:53:00:00:01',transport:'GigE',ip:''}))};
  else if(route.endsWith('/parameters')){const id=route.split('/').at(-2);body=inventory.connected[id];for(const [key,value] of Object.entries(JSON.parse(event.request.postData))){const feature=body.parameters[key]||body[key];feature.value=Number(value)}}
  else if(route.endsWith('/setup/focus/live/1')){captures++;const {camera_id,tab}=JSON.parse(event.request.postData);const selected=cameras.filter(item=>!camera_id||item.id===camera_id);body={frames:selected.map(item=>({camera_id:item.id,serial:item.serial,channel:item.channel,width:640,height:480,sequence:captures,captured_at:new Date().toISOString(),pixel_format:'Mono8'})),results:selected.map(item=>result(item.channel,tab))}}
  else if(route.endsWith('/setup/focus-check')){const value=JSON.parse(event.request.postData);body=result(value.channel,value.tab)}
  else if(route.endsWith('/setup/focus/save-values'))body={values:'All configured focus values'};
  else if(route.endsWith('/datasets/upload-folder')){uploads++;body={id:'focus-fixture',samples:[{id:'focus-sample',channels:{h:'h.png',p:'p.png',d:'d.png',n:'n.png'}}]}}
  else if(route.endsWith('/setup/data-package')){packages++;body={fixture:'data package'}}
  else if(route.endsWith('/preview')||route==='/api/image')binary=true;
  else if(route.endsWith('/system/info'))body={mode:'SETUP',settings:{wt_capacity:16,channel_labels:{h:'Telecentric',n:'Diffuse',p:'Phase',d:'Dark'},inspection_model_type:'rule-based'},session:{username:'fixture',role:'Administrator',logged_in:true}};
  else if(route.endsWith('/auth/current'))body={username:'fixture',role:'Administrator',logged_in:true};
  else if(route==='/api/ui-config/access')body={canCustomize:false,loggedIn:true,role:'Administrator'};
  else if(route==='/api/ui-config')body={manualSkeleton:true,theme:'graphite'};
  else if(route.endsWith('/inspection/live'))body={type:'snapshot',stream_id:'fixture',sequence:0,current_job_id:null,job:null,results:[]};
  else if(route.endsWith('/datasets')||route.endsWith('/system/capabilities'))body=[];
  else if(route.endsWith('/logs'))body={items:[]};
  else if(route.endsWith('/config/image-filters'))body={error_classes:[]};
  else if(route.endsWith('/config/status-symbol-legend'))body={statuses:[],defects:[]};
  else if(route.endsWith('/storage/state'))body={active:false,saved_lenses:0,saved_images:0,event_count:0,position_counts:{},error_counts:{}};
  await client.send('Fetch.fulfillRequest',{requestId:event.requestId,responseCode:200,responseHeaders:[{name:'Content-Type',value:binary?'image/png':'application/json'}],body:binary?image:Buffer.from(JSON.stringify(body)).toString('base64')});
}
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  image=(await sharp(Buffer.from('<svg width="640" height="480"><rect width="640" height="480" fill="black"/><circle cx="320" cy="240" r="202" fill="#959595" stroke="#ddd" stroke-width="3"/><circle cx="320" cy="240" r="167" fill="none" stroke="#666" stroke-width="2"/></svg>')).png().toBuffer()).toString('base64');
  chrome=spawn(process.env.CHROME_BINARY||'/usr/bin/google-chrome',['--headless=new','--no-sandbox','--disable-gpu','--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'],{stdio:'ignore'});
  let port;for(let i=0;i<100;i++){try{port=Number(fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split('\n')[0]);break}catch{await delay(100)}}
  assert(port);browser=connect((await fetch(`http://127.0.0.1:${port}/json/version`).then(r=>r.json())).webSocketDebuggerUrl);await browser.ready;
  const {targetId}=await browser.send('Target.createTarget',{url:'about:blank'});const targets=await fetch(`http://127.0.0.1:${port}/json`).then(r=>r.json());client=connect(targets.find(item=>item.id===targetId).webSocketDebuggerUrl);await client.ready;
  client.on('Runtime.exceptionThrown',item=>errors.push(item.exceptionDetails.exception?.description||item.exceptionDetails.text));
  client.on('Fetch.requestPaused',event=>fixture(event).catch(error=>errors.push(String(error))));
  await client.send('Runtime.enable');await client.send('Page.enable');await client.send('Fetch.enable',{patterns:[{urlPattern:'*/api/*'}]});
  await client.send('Page.addScriptToEvaluateOnNewDocument',{source:`window.WebSocket=class extends EventTarget{static OPEN=1;constructor(){super();this.readyState=3}close(){}send(){}};window.open=()=>null;`});
  await client.send('Emulation.setDeviceMetricsOverride',{width:1366,height:768,deviceScaleFactor:1,mobile:false});
  await client.send('Page.navigate',{url:`${base}/?focus=1`});
  await waitFor(`document.querySelector('.focusWorkbench')`,'Focus popup');
  await waitFor(`document.querySelectorAll('.focusInlineGroup input').length===48`,'all four camera profiles');
  await click('Load live frame');await waitFor(`document.querySelectorAll('.focusCameraGrid img').length===4&&[...document.querySelectorAll('.focusCameraGrid img')].every(img=>img.naturalWidth===640)`,'one-click connection and live frame');
  const initialCaptures=captures;
  await change('[aria-label="Telecentric Brightfield Exposure"]','125');
  for(let i=0;i<100&&!(inventory.connected['camera-1'].exposure_us.value===125&&captures>initialCaptures);i++)await delay(100);
  assert.equal(inventory.connected['camera-1'].exposure_us.value,125,'Exposure auto-applies without Save or Snap');assert(captures>initialCaptures,'Auto-adjustment refreshes the preview');
  await waitFor(`[...document.querySelectorAll('.focusActions button')].some(b=>b.textContent.trim()==='Save to Outbox'&&!b.disabled)`,'live refresh completed');
  await click('Save to Outbox');await waitFor(`document.querySelector('.focusFooterStatus').textContent.includes('saved to Outbox')`,'saved camera profile');
  assert.equal(saved.cameras[0].exposure_us,125);
  await click('Snap');await waitFor(`document.querySelectorAll('.focusCameraGrid img').length===4&&[...document.querySelectorAll('.focusCameraGrid img')].every(img=>img.naturalWidth===640)`,'decoded four-camera preview');
  assert.equal(inventory.connected['camera-1'].exposure_us.value,125,'Pending exposure applied before capture');
  await waitFor(`[...document.querySelectorAll('.focusToolbar button')].some(b=>b.textContent.trim()==='Grab'&&!b.disabled)`,'snap completed');
  await click('Grab');await waitFor(`document.querySelector('.focusHeaderMode').textContent.includes('Live grab')`,'camera live stream');
  assert.equal(await evaluate(`document.querySelector('[aria-label="Telecentric Brightfield Gain"]').disabled`),false,'Camera parameters remain editable during Grab');
  await change('[aria-label="Telecentric Brightfield Gain"]','5');
  for(let i=0;i<100&&inventory.connected['camera-1'].gain.value!==5;i++)await delay(100);
  assert.equal(inventory.connected['camera-1'].gain.value,5,'Gain changes apply while Grab is running');
  await click('Stop grab');await waitFor(`[...document.querySelectorAll('.focusToolbar button')].some(b=>b.textContent.trim()==='Snap'&&!b.disabled)`,'live adjustment completed');
  for(const theme of ['graphite','premium-white']){
    await evaluate(`(()=>{const prefs=JSON.parse(localStorage.getItem('lens-ui-prefs-v13')||'{}');prefs.theme=${JSON.stringify(theme)};prefs.manualSkeleton=true;prefs.themeProfiles={};prefs.componentStyles={};prefs.layerGradients={};for(const key of ['customBg','customPanel','customHeader','customButton','customBorder','customText','customAccent'])prefs[key]='';window.dispatchEvent(new StorageEvent('storage',{key:'lens-ui-prefs-v13',newValue:JSON.stringify(prefs)}))})()`);
    await waitFor(`document.documentElement.dataset.theme===${JSON.stringify(theme)}`,'selected theme applied');
    const dropdown=await evaluate(`(()=>{const select=document.querySelector('.focusWorkbench select');const option=select.querySelector('option');return {scheme:getComputedStyle(select).colorScheme,background:getComputedStyle(option).backgroundColor,color:getComputedStyle(option).color}})()`);
    assert.equal(dropdown.scheme,theme==='graphite'?'dark':'light',JSON.stringify(dropdown));assert.notEqual(dropdown.color,dropdown.background,'Dropdown labels contrast with the option surface');
    for(const name of ['Camera System','General','Lens','Focus + Resolution','Lighting']){
      await evaluate(`(()=>{const b=[...document.querySelectorAll('.focusTabs button')].find(b=>b.textContent.endsWith(${JSON.stringify(name)}));b.click()})()`);
      for(const [width,height] of [[1920,1080],[1366,768],[1280,720]]){
        await client.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await delay(120);
        const layout=await evaluate(`(()=>{const box=document.querySelector('.focusWorkbench');return {overflow:[...box.querySelectorAll('.focusCameraCard,.focusCardData,.focusInlineProfile')].filter(el=>el.scrollHeight>el.clientHeight+2||el.scrollWidth>el.clientWidth+2).map(el=>[el.className,el.scrollHeight,el.clientHeight]),image:Math.min(...[...box.querySelectorAll('.focusCardImage')].map(el=>el.clientHeight)),footer:box.querySelector('.focusFooter').getBoundingClientRect().bottom<=box.getBoundingClientRect().bottom,fit:[...box.querySelectorAll('.focusCardImage img')].every(el=>getComputedStyle(el).objectFit==='contain')}})()`);
        assert.deepEqual(layout.overflow,[],`${theme}/${name}/${width}: no clipped or scrolling content`);assert(layout.image>=90);assert(layout.footer);assert(layout.fit);
        if(width===1366){const shot=await client.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,`focus-${theme}-${name.replaceAll(' ','-')}.png`),Buffer.from(shot.data,'base64'))}
      }
    }
  }
  await click('Data package');await waitFor(`document.querySelector('.focusFooterStatus').textContent.includes('Data package downloaded')`,'live data package');assert.equal(uploads,1);assert.equal(packages,1);
  await click('Run check');await waitFor(`document.querySelector('.focusFooterStatus').textContent.includes('estimate complete')`,'offline focus evaluation');assert.equal(uploads,1,'Existing setup upload is reused');
  await click('Save values');await waitFor(`document.querySelector('.focusFooterStatus').textContent.includes('All configured values exported')`,'all-values export');assert.equal(writes.filter(item=>item.route.endsWith('/setup/focus/save-values')).length,4);
  await evaluate(`(()=>{const select=document.querySelector('[aria-label="Focus capture source"]');Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(select,'d');select.dispatchEvent(new Event('change',{bubbles:true}))})()`);
  const before=captures;await click('Snap');await waitFor(`document.querySelector('.focusFooterStatus').textContent.includes('Fresh camera frame evaluated')`,'single-camera capture');assert.equal(captures,before+1);assert.equal(await evaluate(`document.querySelectorAll('.focusCameraGrid img').length`),4,'Single-camera capture retains the other three previews');
  await click('Evaluation limits');await waitFor(`document.querySelector('.focusLimitsTable')`,'limits editor');await change('.focusLimitsTable input[type="number"]','1');await click('Save limits');await waitFor(`document.querySelector('.focusFooterStatus').textContent.includes('Focus limits saved')`,'limits saved');assert.equal(config.limits[0].acceptable_min,1);await click('Evaluation limits');
  await click('Grab');await waitFor(`document.querySelector('.focusHeaderMode').textContent.includes('Live grab')`,'continuous capture');assert(await evaluate(`[...document.querySelectorAll('.focusTabs button')].every(b=>b.disabled)`),'Tabs lock during Grab');await click('Stop grab');await waitFor(`!document.querySelector('.focusHeaderMode').textContent.includes('Live grab')`,'grab stopped');
  assert(captures>=2);assert.deepEqual(errors,[]);assert(!writes.some(item=>item.route.includes('/inspect')||item.route.includes('/history')),'Focus does not run production inspection or change history');
  console.log('PASS Focus: 5 tabs, 48 profile controls, dark/light at 1080p/768p/720p, camera save/apply, four/single previews, grab locking, offline evaluation, limits, values and live data-package export.');
})().catch(async error=>{console.error(error,errors);if(client){try{const shot=await client.send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(output,'focus-failure.png'),Buffer.from(shot.data,'base64'))}catch{}}process.exitCode=1}).finally(async()=>{client?.close();browser?.close();chrome?.kill();await delay(250);fs.rmSync(profile,{recursive:true,force:true})});

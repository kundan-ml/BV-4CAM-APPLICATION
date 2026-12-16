'use client';

import {useCallback,useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {Crosshair,Focus,Maximize2,Minimize2,Minus,MousePointer2,Plus,RotateCcw,ScanSearch} from 'lucide-react';
import type {Defect,StatusSymbolLegend} from '@/types';
import {constrainImagePan} from '@/lib/image-pan';
import {persistCanvasView,readCanvasView,rememberCanvasView,restoreCanvasView,saveCanvasView,type CanvasView,type SavedCanvasView} from '@/lib/canvas-view';
import {fetchPreviewBlob,decodedPreview} from '@/lib/preview-cache';
import {defectBounds,defectPolygon,defectRoiColor,detectionDisplayName,hitTestDefects,isDetectionBox} from '@/lib/inspection-display';
import {CanvasPopupDetailsPanel} from './CanvasPopupDetailsPanel';

type Probe={x:number;y:number;gray:number|null};
export type CanvasPopupDetails={status?:string;rows:{label:string;value:string|number|null|undefined}[]};
type Props={popupDetails?:CanvasPopupDetails;popupControls?:ReactNode;imageUrl:string;viewKey?:string;thumbnailUrl?:string;live?:boolean;onDimensions?:(width:number,height:number)=>void;defects:Defect[];selectedDefect?:number;showDefects?:boolean;showCrosshair?:boolean;showProbe?:boolean;onProbe?:(p:Probe)=>void;onSelectDefect?:(index:number)=>void;bottomLensOffset?:{x:number;y:number};legend?:StatusSymbolLegend|null};
type View=CanvasView;

export function InspectionCanvas({imageUrl,viewKey,thumbnailUrl,live=false,onDimensions,defects,selectedDefect=-1,showDefects=true,showCrosshair=true,showProbe=true,onProbe,onSelectDefect,bottomLensOffset,popupDetails,popupControls,legend}:Props){
 const storageKey=viewKey??imageUrl;
 const dimensionsCallback=useRef(onDimensions);dimensionsCallback.current=onDimensions;
 const fullResolution=useRef(false);
 const host=useRef<HTMLDivElement>(null);const canvas=useRef<HTMLCanvasElement>(null);const source=useRef<HTMLImageElement|null>(null);const pixels=useRef<HTMLCanvasElement|null>(null);const frame=useRef<number|null>(null);const activeImage=useRef('');const activeViewKey=useRef('');const loadSequence=useRef(0);const lastSize=useRef({width:0,height:0});
 const activePointers=useRef(new Map<number,{x:number;y:number;startX:number;startY:number}>());
 const pinch=useRef<{distance:number;scale:number;imageX:number;imageY:number}|null>(null);
 const gestureHadPinch=useRef(false);
 const viewRef=useRef<View>({scale:1,x:0,y:0});
 const pendingViewSave=useRef<{key:string;saved:SavedCanvasView}|null>(null);
 const flushPendingView=useCallback(()=>{const pending=pendingViewSave.current;if(pending){persistCanvasView(pending.key,pending.saved);pendingViewSave.current=null}},[]);
 const[view,setRawView]=useState<View>({scale:1,x:0,y:0});const[drag,setDrag]=useState<{sx:number;sy:number;vx:number;vy:number}|null>(null);const[state,setState]=useState<'idle'|'loading'|'ready'|'error'>('idle');const[error,setError]=useState('');const[probe,setProbe]=useState<Probe|null>(null);const[expanded,setExpanded]=useState(false);const[popupAspect,setPopupAspect]=useState(16/9);
 const constrainView=useCallback((next:View):View=>{
   const h=host.current,i=source.current;
   if(!h||!i||!i.naturalWidth||!i.naturalHeight)return next;
   const r=h.getBoundingClientRect();
   return {...next,...constrainImagePan(r,{x:next.x,y:next.y,width:i.naturalWidth*next.scale,height:i.naturalHeight*next.scale})};
 },[]);
 const setView=useCallback((update:React.SetStateAction<View>)=>{
   const next=constrainView(typeof update==='function'?update(viewRef.current):update);viewRef.current=next;
   const h=host.current,i=source.current;
   if(h&&i?.naturalWidth&&activeImage.current&&activeViewKey.current){
     const saved=saveCanvasView(next,h.getBoundingClientRect(),{width:i.naturalWidth,height:i.naturalHeight});
     rememberCanvasView(activeViewKey.current,saved);pendingViewSave.current={key:activeViewKey.current,saved};
   }
   setRawView(next);
 },[constrainView]);

 const fit=useCallback(()=>{const h=host.current,i=source.current;if(!h||!i||!i.naturalWidth)return;const r=h.getBoundingClientRect();const padding=Math.max(28,Math.min(r.width,r.height)*.055);const s=Math.max(.01,Math.min((r.width-padding*2)/i.naturalWidth,(r.height-padding*2)/i.naturalHeight));setView({scale:s,x:(r.width-i.naturalWidth*s)/2,y:(r.height-i.naturalHeight*s)/2})},[setView]);
 const restoreOrFit=useCallback((url:string)=>{const h=host.current,i=source.current;if(!h||!i)return;const r=h.getBoundingClientRect(),saved=readCanvasView(storageKey,url);lastSize.current={width:r.width,height:r.height};activeImage.current=url;activeViewKey.current=storageKey;if(saved&&(saved.imageWidth||!thumbnailUrl))setView(restoreCanvasView(saved,r,{width:i.naturalWidth,height:i.naturalHeight}));else fit()},[fit,setView,storageKey,thumbnailUrl]);

 useLayoutEffect(()=>{
   flushPendingView();
   const requestId=++loadSequence.current;const objectUrls:string[]=[];setProbe(null);setError('');
   if(!imageUrl){activeImage.current='';activeViewKey.current='';source.current=null;pixels.current=null;setState('idle');return}
   setState('loading');
   if(imageUrl.startsWith('demo:')){
     const parts=imageUrl.split(':'),position=Number(parts[3]||7),channel=parts[4]||'h',status=parts[5]||'OK';
     const p=document.createElement('canvas');p.width=900;p.height=900;const ctx=p.getContext('2d');
     if(ctx){
       ctx.fillStyle='#000000';ctx.fillRect(0,0,900,900);
       ctx.save();ctx.shadowColor='rgba(218,238,242,.48)';ctx.shadowBlur=34;ctx.beginPath();ctx.arc(450,450,340,0,Math.PI*2);ctx.fillStyle=channel==='d'?'#535d61':'#aeb5b3';ctx.fill();ctx.restore();
       const lens=ctx.createRadialGradient(410,390,45,450,450,332);lens.addColorStop(0,channel==='d'?'#6f787a':'#cbd0cd');lens.addColorStop(.52,channel==='d'?'#596365':'#afb6b3');lens.addColorStop(.88,channel==='d'?'#434d50':'#929b99');lens.addColorStop(1,'#d6dcd8');ctx.beginPath();ctx.arc(450,450,323,0,Math.PI*2);ctx.fillStyle=lens;ctx.fill();
       ctx.strokeStyle='rgba(5,11,14,.94)';ctx.lineWidth=8;ctx.beginPath();ctx.arc(450,450,295,0,Math.PI*2);ctx.stroke();
       ctx.strokeStyle='rgba(238,246,244,.13)';ctx.lineWidth=2;for(let radius=82;radius<282;radius+=31){ctx.beginPath();ctx.arc(450,450,radius,0,Math.PI*2);ctx.stroke()}
       let seed=position*173+29;for(let n=0;n<95;n+=1){seed=(seed*9301+49297)%233280;const angle=(seed/233280)*Math.PI*2;seed=(seed*9301+49297)%233280;const radius=45+(seed/233280)*250;const x=450+Math.cos(angle)*radius,y=450+Math.sin(angle)*radius;ctx.fillStyle=`rgba(25,32,34,${.025+(n%5)*.008})`;ctx.beginPath();ctx.arc(x,y,1+(n%3)*.45,0,Math.PI*2);ctx.fill()}
       ctx.strokeStyle='rgba(20,28,30,.58)';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(600,420);ctx.lineTo(673,440);ctx.lineTo(704,434);ctx.stroke();ctx.beginPath();ctx.moveTo(618,447);ctx.lineTo(682,460);ctx.stroke();
       if(status!=='OK'){ctx.strokeStyle=status==='NOK'?'#ff2f8f':'#f2b94b';ctx.lineWidth=6;ctx.lineCap='round';[[.78,.24,.89,.33],[.75,.72,.86,.68],[.22,.71,.27,.75]].slice(0,status==='NOK'?3:1).forEach(([x1,y1,x2,y2])=>{ctx.beginPath();ctx.moveTo(x1*900,y1*900);ctx.quadraticCurveTo((x1+x2)*450+12,y1*900-18,x2*900,y2*900);ctx.stroke()})}
       ctx.strokeStyle='rgba(255,255,255,.88)';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(430,450);ctx.lineTo(470,450);ctx.moveTo(450,430);ctx.lineTo(450,470);ctx.stroke();
     }
     const i=new Image();i.decoding='async';i.onload=()=>{if(requestId!==loadSequence.current)return;source.current=i;fullResolution.current=true;pixels.current=p;dimensionsCallback.current?.(i.naturalWidth,i.naturalHeight);setState('ready');requestAnimationFrame(()=>{if(requestId===loadSequence.current)restoreOrFit(imageUrl)})};i.src=p.toDataURL('image/png');
     return;
   }
   const controller=new AbortController();
   const notifyDimensions=dimensionsCallback.current;
   let fullReady=false;
   const load=async(url:string,full:boolean)=>{
     const blob=await fetchPreviewBlob(url,controller.signal,'high');
     if(controller.signal.aborted||requestId!==loadSequence.current)return;
     const objectUrl=URL.createObjectURL(blob);objectUrls.push(objectUrl);
     const i=new Image();i.decoding='async';i.src=objectUrl;await i.decode();
     if(controller.signal.aborted||requestId!==loadSequence.current||(!full&&fullReady))return;
     if(full)fullReady=true;
     const previous=source.current,upgrading=activeImage.current===imageUrl&&activeViewKey.current===storageKey&&previous;
     source.current=i;fullResolution.current=full;pixels.current=null;setError('');setState('ready');
     if(upgrading){
       // Keep the operator's latest registered center, including thumbnail aspect rounding.
       const viewport=host.current?.getBoundingClientRect();
       if(viewport)setView(v=>restoreCanvasView(saveCanvasView(v,viewport,{width:previous.naturalWidth,height:previous.naturalHeight}),viewport,{width:i.naturalWidth,height:i.naturalHeight}));
     }else restoreOrFit(imageUrl);
     if(full)notifyDimensions?.(i.naturalWidth,i.naturalHeight);
   };
   const full=()=>void load(imageUrl,true).catch(e=>{if(!controller.signal.aborted&&requestId===loadSequence.current){setError(e instanceof Error?e.message:'Unable to load image');setState(source.current?'ready':'error')}});
   const hasThumbnail=thumbnailUrl&&thumbnailUrl!==imageUrl;
   const prepared=hasThumbnail?decodedPreview(thumbnailUrl):undefined;
   if(prepared){source.current=prepared;fullResolution.current=false;pixels.current=null;setState('ready');restoreOrFit(imageUrl);}
   else if(hasThumbnail)void load(thumbnailUrl,false).catch(()=>{/* Full preview remains the fallback. */});
   // Give the latest lightweight frame the connection/decoder first. Obsolete
   // live frames never start a full-resolution request during this grace period.
   const fullTimer=window.setTimeout(full,hasThumbnail?(live?600:80):0);
   return()=>{window.clearTimeout(fullTimer);controller.abort();objectUrls.forEach(url=>URL.revokeObjectURL(url))};
 },[imageUrl,storageKey,thumbnailUrl,live,restoreOrFit,setView,flushPendingView]);

 const paint=useCallback(()=>{
   const c=canvas.current,h=host.current;if(!c||!h)return;const r=h.getBoundingClientRect();if(r.width<2||r.height<2)return;const dpr=Math.min(window.devicePixelRatio||1,2);const w=Math.max(1,Math.round(r.width*dpr)),hh=Math.max(1,Math.round(r.height*dpr));if(c.width!==w||c.height!==hh){c.width=w;c.height=hh;c.style.width=`${r.width}px`;c.style.height=`${r.height}px`}
   const ctx=c.getContext('2d');if(!ctx)return;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,r.width,r.height);ctx.fillStyle='#000000';ctx.fillRect(0,0,r.width,r.height);
   const i=source.current;if(!i){
     ctx.textAlign='center';ctx.fillStyle=state==='error'?'#ff8da0':'#87a1b6';ctx.font='600 13px Inter,system-ui';ctx.fillText(state==='loading'?'Loading inspection image…':state==='error'?'Image preview unavailable':'Select a lens to start inspection',r.width/2,r.height/2-4);if(state==='error'){ctx.fillStyle='#60798d';ctx.font='11px Inter,system-ui';ctx.fillText(error.slice(0,90),r.width/2,r.height/2+18)}return;
   }
   ctx.imageSmoothingEnabled=true;ctx.imageSmoothingQuality='high';ctx.drawImage(i,view.x,view.y,i.naturalWidth*view.scale,i.naturalHeight*view.scale);
   const showingRequestedFrame=state==='ready'&&activeImage.current===imageUrl;
   if(showDefects&&showingRequestedFrame){const focused=selectedDefect>=0;defects.forEach((d,index)=>{
     const bounds=defectBounds(d);if(!bounds)return;const[x,y,bw,bh]=bounds;
     const rx=view.x+x*i.naturalWidth*view.scale,ry=view.y+y*i.naturalHeight*view.scale,rw=bw*i.naturalWidth*view.scale,rh=bh*i.naturalHeight*view.scale;
     const selected=focused&&index===selectedDefect,defectColor=defectRoiColor(d,popupDetails?.status),color=focused&&!selected&&!isDetectionBox(d)?'rgba(164,174,182,.72)':defectColor;
     ctx.save();ctx.strokeStyle=color;ctx.lineWidth=selected?3:(focused?1:1.8);ctx.setLineDash(focused&&!selected?[4,5]:[]);ctx.shadowColor=color;ctx.shadowBlur=selected?12:0;
     const polygon=defectPolygon(d);
     if(polygon){ctx.beginPath();polygon.forEach(([px,py],point)=>{const xx=view.x+px*i.naturalWidth*view.scale,yy=view.y+py*i.naturalHeight*view.scale;if(point===0)ctx.moveTo(xx,yy);else ctx.lineTo(xx,yy)});ctx.closePath();ctx.stroke()}else ctx.strokeRect(rx,ry,rw,rh);
     if(!focused||selected){ctx.shadowBlur=4;const label=`${detectionDisplayName(d.name,legend)} · ${Math.round(d.confidence*100)}%`;ctx.font='600 11px Inter,system-ui';ctx.fillStyle=defectColor;ctx.fillText(label,rx+4,Math.max(15,ry-9))}ctx.restore();
   })}
   if(showCrosshair){const cx=view.x+i.naturalWidth*view.scale/2,cy=view.y+i.naturalHeight*view.scale/2;ctx.save();ctx.strokeStyle='rgba(81,188,255,.78)';ctx.lineWidth=1;ctx.setLineDash([7,7]);ctx.beginPath();ctx.moveTo(cx-90,cy);ctx.lineTo(cx+90,cy);ctx.moveTo(cx,cy-90);ctx.lineTo(cx,cy+90);ctx.stroke();ctx.setLineDash([]);ctx.beginPath();ctx.arc(cx,cy,8,0,Math.PI*2);ctx.stroke();ctx.restore()}
   if(showCrosshair&&showingRequestedFrame&&fullResolution.current&&bottomLensOffset&&Number.isFinite(bottomLensOffset.x)&&Number.isFinite(bottomLensOffset.y)){
     const cx=view.x+(i.naturalWidth/2+bottomLensOffset.x)*view.scale,cy=view.y+(i.naturalHeight/2+bottomLensOffset.y)*view.scale;
     ctx.save();ctx.strokeStyle='#65a8ff';ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(cx-18,cy-18);ctx.lineTo(cx+18,cy+18);ctx.moveTo(cx-18,cy+18);ctx.lineTo(cx+18,cy-18);ctx.stroke();ctx.restore();
   }
 },[bottomLensOffset,defects,error,imageUrl,legend,popupDetails?.status,selectedDefect,showCrosshair,showDefects,state,view]);

 useLayoutEffect(()=>{paint()},[paint,expanded]);
 // A CSS entrance transform changes the measured viewport without firing a
 // ResizeObserver. Reconcile once it finishes so painting and pointer hit
 // tests use the same final geometry at every desktop display scale.
 useEffect(()=>{
   if(!expanded)return;
   const popup=host.current?.closest('.canvasPopupWindow');
   if(!popup)return;
   const align=()=>{
     const h=host.current;if(!h)return;
     const next=h.getBoundingClientRect(),previous=lastSize.current;
     if(previous.width>0&&previous.height>0){
       setView(current=>({...current,x:current.x+(next.width-previous.width)/2,y:current.y+(next.height-previous.height)/2}));
     }
     lastSize.current={width:next.width,height:next.height};
   };
   popup.addEventListener('animationend',align);
   return()=>popup.removeEventListener('animationend',align);
 },[expanded,setView]);
 useEffect(()=>{
   const h=host.current,i=source.current;
   if(state!=='ready'||activeImage.current!==imageUrl||activeViewKey.current!==storageKey||!h||!i?.naturalWidth)return;
   // Capture the loaded image's dimensions now; an asynchronous decode may replace it later.
   const pending={key:storageKey,saved:saveCanvasView(viewRef.current,h.getBoundingClientRect(),{width:i.naturalWidth,height:i.naturalHeight})};
   pendingViewSave.current=pending;
   const timer=window.setTimeout(()=>{persistCanvasView(pending.key,pending.saved);if(pendingViewSave.current===pending)pendingViewSave.current=null},120);
   return()=>window.clearTimeout(timer);
 },[imageUrl,storageKey,state,view]);
 useEffect(()=>{window.addEventListener('pagehide',flushPendingView);return()=>{window.removeEventListener('pagehide',flushPendingView);flushPendingView()}},[flushPendingView]);
 useEffect(()=>{const h=host.current;if(!h)return;let resizeFrame=0;const align=()=>{cancelAnimationFrame(resizeFrame);resizeFrame=requestAnimationFrame(()=>requestAnimationFrame(()=>{const r=h.getBoundingClientRect(),previous=lastSize.current;if(state==='ready'&&source.current&&previous.width>0&&previous.height>0&&(Math.abs(r.width-previous.width)>1||Math.abs(r.height-previous.height)>1)){setView(v=>{const centerX=(previous.width/2-v.x)/v.scale,centerY=(previous.height/2-v.y)/v.scale;return{...v,x:r.width/2-centerX*v.scale,y:r.height/2-centerY*v.scale}})}lastSize.current={width:r.width,height:r.height}}))};const r=h.getBoundingClientRect(),previous=lastSize.current;if(previous.width>0&&previous.height>0&&state==='ready'){setView(v=>{const centerX=(previous.width/2-v.x)/v.scale,centerY=(previous.height/2-v.y)/v.scale;return{...v,x:r.width/2-centerX*v.scale,y:r.height/2-centerY*v.scale}})}lastSize.current={width:r.width,height:r.height};const ro=new ResizeObserver(align);ro.observe(h);window.addEventListener('resize',align);document.addEventListener('visibilitychange',align);return()=>{cancelAnimationFrame(resizeFrame);ro.disconnect();window.removeEventListener('resize',align);document.removeEventListener('visibilitychange',align)}},[state,expanded]);
 useEffect(()=>{if(!expanded)return;const previous=document.body.style.overflow;document.body.style.overflow='hidden';const close=(e:KeyboardEvent)=>{if(e.key==='Escape')setExpanded(false)};window.addEventListener('keydown',close);return()=>{document.body.style.overflow=previous;window.removeEventListener('keydown',close)}},[expanded]);

 function zoomAt(factor:number,cx?:number,cy?:number){const h=host.current,i=source.current;if(!h||!i)return;const rect=h.getBoundingClientRect(),px=cx??rect.width/2,py=cy??rect.height/2;setView(v=>{const ns=Math.max(.025,Math.min(12,v.scale*factor));const ix=(px-v.x)/v.scale,iy=(py-v.y)/v.scale;return{scale:ns,x:px-ix*ns,y:py-iy*ns}})}
 function wheel(e:React.WheelEvent){e.preventDefault();const rect=e.currentTarget.getBoundingClientRect();zoomAt(e.deltaY<0?1.13:.885,e.clientX-rect.left,e.clientY-rect.top)}
 function pointerDown(e:React.PointerEvent){
   if(e.pointerType==='mouse'&&e.button!==0)return;
   e.currentTarget.setPointerCapture(e.pointerId);
   activePointers.current.set(e.pointerId,{x:e.clientX,y:e.clientY,startX:e.clientX,startY:e.clientY});
   if(activePointers.current.size===1){gestureHadPinch.current=false;pinch.current=null;setDrag({sx:e.clientX,sy:e.clientY,vx:viewRef.current.x,vy:viewRef.current.y});return}
   gestureHadPinch.current=true;
   const [a,b]=Array.from(activePointers.current.values());
   const rect=e.currentTarget.getBoundingClientRect(),midX=(a.x+b.x)/2-rect.left,midY=(a.y+b.y)/2-rect.top,v=viewRef.current;
   pinch.current={distance:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y)),scale:v.scale,imageX:(midX-v.x)/v.scale,imageY:(midY-v.y)/v.scale};
   setDrag(null);
 }
 function updateProbe(e:React.PointerEvent){const h=host.current,i=source.current;if(!showProbe||!h||!i||!fullResolution.current||state!=='ready'||activeImage.current!==imageUrl)return;let p=pixels.current;if(!p){p=document.createElement('canvas');p.width=i.naturalWidth;p.height=i.naturalHeight;p.getContext('2d',{willReadFrequently:true})?.drawImage(i,0,0);pixels.current=p;}const r=h.getBoundingClientRect(),px=e.clientX-r.left,py=e.clientY-r.top,ix=Math.floor((px-view.x)/view.scale),iy=Math.floor((py-view.y)/view.scale);if(ix<0||iy<0||ix>=i.naturalWidth||iy>=i.naturalHeight){setProbe(null);return}let gray:number|null=null;try{const d=p.getContext('2d',{willReadFrequently:true})?.getImageData(ix,iy,1,1).data;if(d)gray=Math.round(.299*d[0]+.587*d[1]+.114*d[2])}catch{}const next={x:ix,y:iy,gray};setProbe(next);onProbe?.(next)}
 function pointerMove(e:React.PointerEvent){
   const pointer=activePointers.current.get(e.pointerId);
   if(pointer){pointer.x=e.clientX;pointer.y=e.clientY}
   if(activePointers.current.size>=2&&pinch.current){
     const [a,b]=Array.from(activePointers.current.values());
     const rect=e.currentTarget.getBoundingClientRect(),gesture=pinch.current;
     const scale=Math.max(.025,Math.min(12,gesture.scale*Math.hypot(a.x-b.x,a.y-b.y)/gesture.distance));
     const midX=(a.x+b.x)/2-rect.left,midY=(a.y+b.y)/2-rect.top;
     const next=constrainView({scale,x:midX-gesture.imageX*scale,y:midY-gesture.imageY*scale});
     viewRef.current=next;
     setView(next);
   }else if(pointer&&drag){
     const next=constrainView({...viewRef.current,x:drag.vx+e.clientX-drag.sx,y:drag.vy+e.clientY-drag.sy});
     viewRef.current=next;
     setView(next);
   }
   if(e.pointerType==='mouse'&&activePointers.current.size<2)updateProbe(e);
 }
 function pointerEnd(e:React.PointerEvent){
   const pointer=activePointers.current.get(e.pointerId);
   if(e.type==='pointercancel')gestureHadPinch.current=true;
   if(pointer&&e.type!=='pointercancel'&&activePointers.current.size===1&&!gestureHadPinch.current&&Math.hypot(e.clientX-pointer.startX,e.clientY-pointer.startY)<8){
     if(e.pointerType==='touch')updateProbe(e);
     const image=source.current,rect=host.current?.getBoundingClientRect();
     if(image&&rect&&showDefects&&state==='ready'&&activeImage.current===imageUrl){
       const index=hitTestDefects(defects,(e.clientX-rect.left-viewRef.current.x)/(image.naturalWidth*viewRef.current.scale),(e.clientY-rect.top-viewRef.current.y)/(image.naturalHeight*viewRef.current.scale));
       onSelectDefect?.(index===selectedDefect?-1:index);
     }
   }
   activePointers.current.delete(e.pointerId);
   if(activePointers.current.size===0)gestureHadPinch.current=false;
   if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);
   pinch.current=null;
   const remaining=activePointers.current.values().next().value;
   const v=viewRef.current;
   setDrag(remaining?{sx:remaining.x,sy:remaining.y,vx:v.x,vy:v.y}:null);
 }
 function oneToOne(){const h=host.current,i=source.current;if(!h||!i)return;const r=h.getBoundingClientRect();setView({scale:1,x:(r.width-i.naturalWidth)/2,y:(r.height-i.naturalHeight)/2})}
 function focusDefect(){const i=source.current,h=host.current,d=defects[selectedDefect],bounds=d?defectBounds(d):null;if(!i||!h||!bounds||activeImage.current!==imageUrl)return;const[x,y,w,hh]=bounds,r=h.getBoundingClientRect();const targetW=Math.max(w*i.naturalWidth,60),targetH=Math.max(hh*i.naturalHeight,60),s=Math.min(r.width*.58/targetW,r.height*.58/targetH,8);const cx=(x+w/2)*i.naturalWidth,cy=(y+hh/2)*i.naturalHeight;setView({scale:s,x:r.width/2-cx*s,y:r.height/2-cy*s})}
 function toggleExpanded(){if(!expanded){const image=source.current,r=host.current?.getBoundingClientRect();if(image?.naturalWidth&&image.naturalHeight)setPopupAspect(image.naturalWidth/image.naturalHeight);else if(r&&r.width>0&&r.height>0)setPopupAspect(Math.max(.55,Math.min(2.4,r.width/r.height)))}setExpanded(value=>!value)}
 const canvasView=<div className={`canvasHost canvas-${state} ${expanded?'canvasPopupHost':''}`} ref={host} onWheel={wheel} onPointerDown={pointerDown} onPointerMove={pointerMove} onPointerUp={pointerEnd} onPointerCancel={pointerEnd} onPointerLeave={e=>{if(e.pointerType==='mouse'&&!activePointers.current.has(e.pointerId))setProbe(null)}} onDoubleClick={fit}>
   <canvas ref={canvas}/><div className="scanBeam" aria-hidden/>
   <div className="canvasTools" onPointerDown={e=>e.stopPropagation()}><button onClick={()=>zoomAt(1.22)} title="Zoom in" aria-label="Zoom in"><Plus/></button><button onClick={()=>zoomAt(.82)} title="Zoom out" aria-label="Zoom out"><Minus/></button><button onClick={fit} title="Fit image" aria-label="Fit image"><RotateCcw/></button><button onClick={oneToOne} title="1:1 pixels" aria-label="Show image at 1:1 pixels"><ScanSearch/></button><button onClick={focusDefect} disabled={!defects[selectedDefect]||!defectBounds(defects[selectedDefect])} title="Focus selected defect" aria-label="Focus selected defect"><Focus/></button><button onClick={toggleExpanded} title={expanded?'Close expanded viewer':'Open expanded viewer'} aria-label={expanded?'Close expanded viewer':'Open expanded viewer'}>{expanded?<Minimize2/>:<Maximize2/>}</button></div>
   {showProbe&&probe&&<div className="pixelProbe"><MousePointer2/><b>X {probe.x}</b><b>Y {probe.y}</b><b>Gray {probe.gray??'—'}</b></div>}
   {state==='ready'&&<label className="canvasZoomControl" onPointerDown={e=>e.stopPropagation()}><span>Zoom</span><input type="range" min="2.5" max="1200" step="2.5" value={Math.max(2.5,Math.min(1200,view.scale*100))} onChange={e=>zoomAt(Number(e.target.value)/(viewRef.current.scale*100))} aria-label="Image zoom percentage"/><output>{Math.round(view.scale*100)}%</output></label>}
   <div className="canvasHint"><Crosshair/><span className="canvasMouseHint">drag to pan · wheel to zoom · double click fit</span><span className="canvasTouchHint">drag to pan · pinch to zoom · use Fit to reset</span></div>
   {state==='ready'&&<div className="canvasScale"><span style={{'--scale-bar-width':`${Math.max(20,Math.min(280,Math.round(220*view.scale)))}px`} as React.CSSProperties}/><b>1 cm · {Math.round(view.scale*100)}%</b></div>}
 </div>;
 if(expanded&&typeof document!=='undefined')return createPortal(<div className="canvasPopupBackdrop" role="dialog" aria-modal="true" aria-label="Expanded inspection image" onPointerDown={e=>{if(e.target===e.currentTarget)setExpanded(false)}}><div className="canvasPopupWindow" style={{'--canvas-popup-ratio':String(popupAspect)} as React.CSSProperties}><div className="canvasPopupHeader"><span><i/><span><b>Inspection Image</b><em>Precision viewer</em></span></span><small><span className="canvasMouseHint">Scroll to zoom · drag to inspect · double-click to fit · Esc to close</span><span className="canvasTouchHint">Pinch to zoom · drag to inspect · tap Fit to reset</span></small><button onClick={()=>setExpanded(false)}><Minimize2/>Close</button></div><div className="canvasPopupBody"><div className="canvasPopupImageArea"><div className="canvasPopupStage"><i className="canvasCorner topLeft"/><i className="canvasCorner topRight"/><i className="canvasCorner bottomLeft"/><i className="canvasCorner bottomRight"/>{canvasView}</div></div><CanvasPopupDetailsPanel details={popupDetails} legend={legend} controls={popupControls} defects={defects} selectedDefect={selectedDefect} onSelectDefect={onSelectDefect} zoom={view.scale} live={live}/></div></div></div>,document.body);
 return canvasView
}

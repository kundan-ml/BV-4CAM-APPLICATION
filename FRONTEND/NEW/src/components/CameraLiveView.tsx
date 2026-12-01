'use client';

import {useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Camera,Maximize2,X} from 'lucide-react';
import {hardwareApi,type CameraAssignment,type CameraState} from '@/lib/hardware';
import {CameraParameterEditor} from './CameraParameterEditor';
import {useCameraGrab} from './useCameraGrab';
import '@/app/live-camera.css';

type Frame={blob:Blob;width:number;height:number;brightness:number|null;contrast:number|null};

function useFrameUrl(frame:Frame|null){
  const [url,setUrl]=useState('');
  useEffect(()=>{
    if(!frame){setUrl('');return}
    const next=URL.createObjectURL(frame.blob);
    setUrl(next);
    return()=>URL.revokeObjectURL(next);
  },[frame]);
  return url;
}

export function CameraLiveView({camera,connection,editable,onUpdate,onClose,preview}:{camera:CameraAssignment;connection:CameraState;editable:boolean;onUpdate:(value:CameraState)=>void;onClose:()=>void;preview?:string}){
  const [frame,setFrame]=useState<Frame|null>(null);
  const [reference,setReference]=useState<Frame|null>(null);
  const [zoom,setZoom]=useState(1);
  const [notice,setNotice]=useState('');
  const closeButton=useRef<HTMLButtonElement>(null);
  const closeRef=useRef(onClose);closeRef.current=onClose;
  const frameUrl=useFrameUrl(frame);
  const referenceUrl=useFrameUrl(reference);
  const live=useCameraGrab(async()=>{
    const capture=await hardwareApi.focusFrame(camera.head,'general',camera.id);
    const current=capture.frames[0];
    if(!current)throw new Error('The camera returned no preview.');
    const response=await fetch(hardwareApi.previewUrl(current),{signal:AbortSignal.timeout(20000)});
    if(!response.ok)throw new Error('The camera preview could not be loaded.');
    const metrics=capture.results[0]?.metrics||[];
    setFrame({blob:await response.blob(),width:current.width,height:current.height,
      brightness:metrics.find(item=>item.key==='brightness')?.value??null,
      contrast:metrics.find(item=>item.key==='contrast')?.value??null});
    setNotice('');
  },error=>setNotice(error.message));

  useEffect(()=>{
    closeButton.current?.focus();
    function key(event:KeyboardEvent){
      if(event.key==='Escape'){
        event.preventDefault();event.stopImmediatePropagation();closeRef.current();
      }
    }
    window.addEventListener('keydown',key,true);
    return()=>window.removeEventListener('keydown',key,true);
  },[]);
  useEffect(()=>{if(!editable)live.stop()},[editable]);
  const difference=(key:'brightness'|'contrast')=>{
    const current=frame?.[key],before=reference?.[key];
    if(current==null)return '—';
    if(before==null)return current.toFixed(2);
    const delta=current-before;
    return `${current.toFixed(2)} (${delta>=0?'+':''}${delta.toFixed(2)})`;
  };

  return createPortal(<div className="cameraWorkbenchBackdrop canvasPopupBackdrop">
    <section className="cameraWorkbench" role="dialog" aria-modal="true" aria-label="Enlarged camera tuning">
      <header><Maximize2/><h2>{camera.name}</h2><span>Head {camera.head} · {camera.serial}</span>
        <button ref={closeButton} type="button" aria-label="Close camera tuning" onClick={onClose}><X/></button></header>
      <div className="cameraWorkbenchBody">
        <div className="cameraWorkbenchVisual">
          <div className={`cameraWorkbenchImages ${referenceUrl?'with-reference':''}`}>
            {referenceUrl&&<figure><figcaption>Reference</figcaption><div><img src={referenceUrl} alt="Pinned camera reference" style={{width:`${zoom*100}%`,height:zoom===1?'100%':'auto'}}/></div></figure>}
            <figure><figcaption>Camera · {frame?.width||connection.width} × {frame?.height||connection.height}</figcaption><div>
              {frameUrl||preview?<img src={frameUrl||preview} alt={`${camera.name} enlarged preview`} style={{width:`${zoom*100}%`,height:zoom===1?'100%':'auto'}}/>:<span>Snap or grab a frame to start tuning.</span>}
            </div></figure>
          </div>
          <div className="cameraWorkbenchTools">
            <label>Zoom <input type="range" min={1} max={5} step={0.25} value={zoom} onChange={event=>setZoom(Number(event.target.value))}/> {Math.round(zoom*100)}%</label>
            <button type="button" disabled={!frame} onClick={()=>setReference(frame)}>Pin reference</button>
            {reference&&<button type="button" onClick={()=>setReference(null)}>Clear reference</button>}
            <span>Brightness {difference('brightness')} · Contrast {difference('contrast')}</span>
          </div>
        </div>
        <aside><CameraParameterEditor camera={connection} editable={editable} busy={live.changing}
          onApply={changes=>void live.change(async()=>{
            const value=await hardwareApi.configure(camera.id,changes);
            onUpdate(value);
            setNotice('Camera parameters applied.');
          })}/></aside>
      </div>
      <footer><span role="status">{notice||(live.grabbing?'Grabbing fresh frames':live.snapping?'Capturing…':'Ready')}</span>
        <button type="button" disabled={!editable||live.grabbing||live.snapping||live.changing} onClick={()=>void live.snap()}><Camera/>Snap</button>
        <button type="button" disabled={!editable||live.changing} onClick={()=>live.grabbing?live.stop():void live.start()}>{live.grabbing?'Stop grab':'Grab'}</button>
      </footer>
    </section>
  </div>,document.body);
}

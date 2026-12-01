'use client';

import {useEffect,useState} from 'react';
import type {CameraParameterChange,CameraParameterKey,CameraState} from '@/lib/hardware';

const BASIC_PARAMETERS:readonly [CameraParameterKey,string][]=[['exposure_us','Exposure · µs'],['gain','Gain']];
const CAMERA_PARAMETERS:readonly [CameraParameterKey,string][]=[
  ...BASIC_PARAMETERS,['black_level','Black level'],
  ['height','Height · px'],['width','Width · px'],['offset_x','Offset X · px'],
  ['offset_y','Offset Y · px'],['line_debouncer_time_us','Line 1 debounce · µs'],['reverse_x','Reverse X'],
];

export function CameraParameterEditor({camera,editable,busy,compact,onApply}:{camera:CameraState;editable:boolean;busy?:boolean;compact?:boolean;onApply:(changes:CameraParameterChange)=>void}){
  const [draft,setDraft]=useState<Partial<Record<CameraParameterKey,string>>>({});
  const [error,setError]=useState('');
  useEffect(()=>{setDraft({});setError('')},[camera,compact]);
  function apply(){
    const changes:Record<string,number|boolean>={};
    for(const [key,value] of Object.entries(draft)){
      if(value.trim()===''||!Number.isFinite(Number(value))){
        setError('Enter a number for each changed parameter.');
        return;
      }
      changes[key]=key==='reverse_x'?value==='1':Number(value);
    }
    setError('');
    onApply(changes);
  }
  return <fieldset className="liveCameraParameters" data-compact={compact||undefined} disabled={!editable||busy}>
    <legend>Camera parameters</legend>
    <div className="liveCameraParameterGrid">
      {(compact?BASIC_PARAMETERS:CAMERA_PARAMETERS).map(([key,label])=>{
        const feature=camera.parameters?.[key]||(key==='exposure_us'||key==='gain'?camera[key]:null);
        const value=draft[key]??(feature?String(feature.value):'');
        const update=(next:string)=>setDraft(current=>({...current,[key]:next}));
        return <label key={key}><span>{label}</span>
          {key==='reverse_x'?<input type="checkbox" aria-label={label} checked={value==='1'} disabled={!feature?.writable} onChange={event=>update(event.target.checked?'1':'0')}/>:
            <input type="number" aria-label={key==='exposure_us'?'Camera exposure microseconds':key==='gain'?'Camera gain':label} value={value} min={feature?.min} max={feature?.max} step={feature?.step||'any'} disabled={!feature?.writable} onChange={event=>update(event.target.value)}/>}
          <small>{!feature?'Unavailable':!feature.writable?'Read-only':key==='reverse_x'?'':`${feature.min}–${feature.max}`}</small>
        </label>;
      })}
    </div>
    <button type="button" disabled={Object.keys(draft).length===0} onClick={apply}>Apply to camera</button>
    {error&&<span role="alert">{error}</span>}
  </fieldset>;
}

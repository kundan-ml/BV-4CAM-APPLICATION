'use client';

import {useRef,useState} from 'react';
import {hardwareApi,type CameraAssignment,type CameraPfsReport} from '@/lib/hardware';
import {downloadBlob} from '@/lib/image-window';

export function CameraPfsPanel({camera,disabled,onApplied}:{camera:CameraAssignment;disabled:boolean;onApplied:()=>Promise<unknown>}){
  const [file,setFile]=useState<File|null>(null);
  const [report,setReport]=useState<CameraPfsReport|null>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const input=useRef<HTMLInputElement>(null);
  async function run(action:()=>Promise<void>){
    if(disabled||busy)return;
    setBusy(true);setError('');
    try{await action()}catch(cause){setError(cause instanceof Error?cause.message:String(cause))}
    finally{setBusy(false)}
  }
  return <details className="hardwarePfs">
    <summary>Camera PFS backup</summary>
    <div>
      <button type="button" disabled={disabled||busy} onClick={()=>void run(async()=>{
        const data=await hardwareApi.exportPfs(camera.id);
        downloadBlob(data,`${camera.serial}.pfs`);
      })}>Export native PFS</button>
      <button type="button" disabled={disabled||busy} onClick={()=>input.current?.click()}>Validate PFS</button>
      <input ref={input} hidden type="file" accept=".pfs" aria-label="Native camera PFS" onChange={event=>{
        const selected=event.target.files?.[0];event.target.value='';if(!selected)return;
        setFile(null);setReport(null);
        void run(async()=>{
          if(selected.size>512*1024)throw new Error('Choose a PFS file within 512 KiB.');
          const result=await hardwareApi.importPfs(camera.id,selected);setFile(selected);setReport(result);
        });
      }}/>
      {report&&<div>
        <p>{report.model} ? {report.serial}</p>
        {Object.entries(report.changes).map(([key,value])=><p key={key}>{key}: {String(value.previous)} ? {String(value.requested)}{report.applied&&` ? Readback ${String(report.readback[key])}`}</p>)}
        {!Object.keys(report.changes).length&&<p>Supported values already match.</p>}
        {report.skipped_features.length>0&&<details><summary>{report.skipped_features.length} features excluded from application</summary><p>{report.skipped_features.join(', ')}</p></details>}
        {report.backup&&<p>Backup saved in camera-pfs-backups/{report.backup}</p>}
        <button type="button" disabled={disabled||busy||!file||report.applied||!Object.keys(report.changes).length} onClick={()=>void run(async()=>{
          if(!file)return;
          setReport(await hardwareApi.importPfs(camera.id,file,report.preview_id));await onApplied();
        })}>Apply temporary settings</button>
      </div>}
      {error&&<p role="alert">{error}</p>}
    </div>
  </details>;
}

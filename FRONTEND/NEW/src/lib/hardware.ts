import {API,request} from './api';
import type {InspectionResult} from '@/types';

export type Illumination='h'|'d'|'n'|'p';
export interface CameraAssignment{id:string;name:string;serial:string;channel:Illumination;head:number;enabled:boolean}
export interface PeripheralAssignment{id:string;name:string;kind:'plc'|'lighting'|'trigger';address:string;protocol:string;enabled:boolean}
export interface HardwareConfig{cameras:CameraAssignment[];peripherals:PeripheralAssignment[]}
export interface CameraParameter{value:number;min:number;max:number;writable:boolean;step?:number|null}
export type CameraParameterKey='exposure_us'|'gain'|'black_level'|'width'|'height'|'offset_x'|'offset_y'|'line_debouncer_time_us'|'reverse_x';
export type CameraParameterChange=Partial<Record<Exclude<CameraParameterKey,'reverse_x'>,number>> & {reverse_x?:boolean};
export interface CameraState{serial:string;connected:boolean;exposure_us:CameraParameter|null;gain:CameraParameter|null;parameters?:Partial<Record<CameraParameterKey,CameraParameter|null>>;width:number;height:number}
export interface CameraDevice{serial:string;model:string;name:string;transport:string;ip:string;mac:string}
export interface HardwareInventory{config:HardwareConfig;connected:Record<string,CameraState>;provider:string;location:string;acquisition_mode:string;peripheral_states:{id:string;status:string;connected:boolean}[]}
export interface FocusCameraInventory{config:Pick<HardwareConfig,'cameras'>;connected:Record<string,CameraState>}
export interface CameraFrame{camera_id:string;serial:string;channel:Illumination;width:number;height:number;pixel_format:string;captured_at:string;sequence:number}
export interface HardwareProfile{id:string;name:string;cameras:CameraAssignment[];network_reference:{serial:string;channel:Illumination;illumination:string;ip:string}[]}
export interface HeadCapture{head:number;capture_id:string;acquisition_mode:'sequential-test-snapshot'|'diffuse-triggered-test-snapshot';capture_span_ms:number;frames:CameraFrame[]}
export type FocusTab='general'|'lens'|'focus-resolution'|'lighting';
type LiveFocusResult={channel:Illumination;tab:FocusTab;status:'green'|'yellow'|'red'|'unavailable';metrics:{key:string;label:string;value:number|null;status:'green'|'yellow'|'red'|'unavailable';optimum:[number,number];acceptable:[number,number];reason?:string}[]};
export interface CameraPfsReport {
  preview_id:string;serial:string;model:string;applied:boolean;backup:string|null;
  changes:Record<string,{previous:number|boolean;requested:number|boolean}>;
  readback:Record<string,number|boolean>;skipped_features:string[];
}
export interface AutomaticCameraRun{
  status:'idle'|'starting'|'running'|'stopping'|'failed';
  mode:'AUTO'|'SETUP';
  head:number|null;
  completed:number;
  error:string|null;
}

const cameraPath=(id:string)=>`/hardware/cameras/${encodeURIComponent(id)}`;
const headPath=(head:number)=>`/hardware/heads/${head}`;
function changed<T>(result:T):T{window.dispatchEvent(new Event('lens-system-changed'));return result}
export const hardwareApi={
  automaticStatus:()=>request<AutomaticCameraRun>('/hardware/automatic'),
  startAutomatic:()=>request<AutomaticCameraRun>('/hardware/automatic',{method:'POST'}),
  stopAutomatic:()=>request<AutomaticCameraRun>('/hardware/automatic',{method:'DELETE'}),
  inventory:()=>request<HardwareInventory>('/hardware'),
  profiles:()=>request<{profiles:HardwareProfile[]}>('/hardware/profiles'),
  save:(value:HardwareConfig)=>request<HardwareInventory>('/hardware',{method:'PUT',body:JSON.stringify(value)}),
  discover:()=>request<{devices:CameraDevice[]}>('/hardware/discover',{method:'POST'}),
  connect:async(id:string)=>changed(await request<CameraState>(`${cameraPath(id)}/connect`,{method:'POST'})),
  disconnect:async(id:string)=>changed(await request<{connected:boolean}>(`${cameraPath(id)}/disconnect`,{method:'POST'})),
  configure:(id:string,parameters:CameraParameterChange)=>request<CameraState>(`${cameraPath(id)}/parameters`,{method:'PUT',body:JSON.stringify(parameters)}),
  capture:(id:string)=>request<CameraFrame>(`${cameraPath(id)}/capture`,{method:'POST',body:JSON.stringify({timeout_ms:3000})}),
  inspect:(id:string,engine:'ml'|'station')=>request<InspectionResult>(`${cameraPath(id)}/inspect`,{method:'POST',body:JSON.stringify({timeout_ms:3000,engine})},180000),
  exportPfs:async(id:string)=>{
    const response=await fetch(`${API}${cameraPath(id)}/pfs`,{signal:AbortSignal.timeout(20000),cache:'no-store'});
    if(!response.ok){const result=await response.json().catch(()=>null);throw new Error(result?.detail||`PFS export failed (HTTP ${response.status}).`)}
    return response.blob();
  },
  importPfs:(id:string,file:File,expected?:string)=>request<CameraPfsReport>(`${cameraPath(id)}/pfs${expected?`?apply=true&expected=${encodeURIComponent(expected)}`:''}`,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file},45000),
  previewUrl:(frame:CameraFrame)=>`${API}${cameraPath(frame.camera_id)}/preview?sequence=${frame.sequence}`,
  connectHead:async(head:number)=>changed(await request<HardwareInventory>(`${headPath(head)}/connect`,{method:'POST'},60000)),
  disconnectHead:async(head:number)=>changed(await request<HardwareInventory>(`${headPath(head)}/disconnect`,{method:'POST'},60000)),
  captureHead:(head:number)=>request<HeadCapture>(`${headPath(head)}/capture`,{method:'POST',body:JSON.stringify({timeout_ms:3000})},45000),
  inspectHead:(head:number,engine:'ml'|'station')=>request<InspectionResult>(`${headPath(head)}/inspect`,{method:'POST',body:JSON.stringify({timeout_ms:3000,engine})},180000),
  focusCameras:async()=>{
    const inventory=await request<FocusCameraInventory>('/setup/focus/cameras');
    if(!Array.isArray(inventory?.config?.cameras)||!inventory.connected||typeof inventory.connected!=='object'){
      throw new Error('The backend did not return camera assignments.');
    }
    return inventory;
  },
  focusFrame:(head:number,tab:FocusTab,cameraId?:string)=>request<{frames:CameraFrame[];results:LiveFocusResult[]}>(`/setup/focus/live/${head}`,{method:'POST',body:JSON.stringify({tab,camera_id:cameraId,timeout_ms:3000})},45000),
};

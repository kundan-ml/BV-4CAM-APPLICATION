import {API,request} from './api';
import type {InspectionResult} from '@/types';

export type Illumination='h'|'d'|'n'|'p';
export interface CameraAssignment{id:string;name:string;serial:string;channel:Illumination;head:number;enabled:boolean}
export interface PeripheralAssignment{id:string;name:string;kind:'plc'|'lighting'|'trigger';address:string;protocol:string;enabled:boolean}
export interface HardwareConfig{cameras:CameraAssignment[];peripherals:PeripheralAssignment[]}
export interface CameraParameter{value:number;min:number;max:number;writable:boolean}
export interface CameraState{serial:string;connected:boolean;exposure_us:CameraParameter|null;gain:CameraParameter|null;width:number;height:number}
export interface CameraDevice{serial:string;model:string;name:string;transport:string;ip:string;mac:string}
export interface HardwareInventory{config:HardwareConfig;connected:Record<string,CameraState>;provider:string;location:string;acquisition_mode:string;peripheral_states:{id:string;status:string;connected:boolean}[]}
export interface CameraFrame{camera_id:string;serial:string;channel:Illumination;width:number;height:number;pixel_format:string;captured_at:string;sequence:number}
export interface HardwareProfile{id:string;name:string;cameras:CameraAssignment[];network_reference:{serial:string;channel:Illumination;illumination:string;ip:string}[]}
export interface HeadCapture{head:number;capture_id:string;acquisition_mode:'sequential-test-snapshot'|'diffuse-triggered-test-snapshot';capture_span_ms:number;frames:CameraFrame[]}

const cameraPath=(id:string)=>`/hardware/cameras/${encodeURIComponent(id)}`;
const headPath=(head:number)=>`/hardware/heads/${head}`;
function changed<T>(result:T):T{window.dispatchEvent(new Event('lens-system-changed'));return result}
export const hardwareApi={
  inventory:()=>request<HardwareInventory>('/hardware'),
  profiles:()=>request<{profiles:HardwareProfile[]}>('/hardware/profiles'),
  save:(value:HardwareConfig)=>request<HardwareInventory>('/hardware',{method:'PUT',body:JSON.stringify(value)}),
  discover:()=>request<{devices:CameraDevice[]}>('/hardware/discover',{method:'POST'}),
  connect:async(id:string)=>changed(await request<CameraState>(`${cameraPath(id)}/connect`,{method:'POST'})),
  disconnect:async(id:string)=>changed(await request<{connected:boolean}>(`${cameraPath(id)}/disconnect`,{method:'POST'})),
  configure:(id:string,parameters:{exposure_us?:number;gain?:number})=>request<CameraState>(`${cameraPath(id)}/parameters`,{method:'PUT',body:JSON.stringify(parameters)}),
  capture:(id:string)=>request<CameraFrame>(`${cameraPath(id)}/capture`,{method:'POST',body:JSON.stringify({timeout_ms:3000})}),
  inspect:(id:string,engine:'ml'|'station')=>request<InspectionResult>(`${cameraPath(id)}/inspect`,{method:'POST',body:JSON.stringify({timeout_ms:3000,engine})},180000),
  previewUrl:(frame:CameraFrame)=>`${API}${cameraPath(frame.camera_id)}/preview?sequence=${frame.sequence}`,
  connectHead:async(head:number)=>changed(await request<HardwareInventory>(`${headPath(head)}/connect`,{method:'POST'},60000)),
  disconnectHead:async(head:number)=>changed(await request<HardwareInventory>(`${headPath(head)}/disconnect`,{method:'POST'},60000)),
  captureHead:(head:number)=>request<HeadCapture>(`${headPath(head)}/capture`,{method:'POST',body:JSON.stringify({timeout_ms:3000})},45000),
  inspectHead:(head:number,engine:'ml'|'station')=>request<InspectionResult>(`${headPath(head)}/inspect`,{method:'POST',body:JSON.stringify({timeout_ms:3000,engine})},180000),
};

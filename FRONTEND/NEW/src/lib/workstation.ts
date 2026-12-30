import {API,request,type MachineSettings,type PipelineExecution} from './api';

export type PipelineStage='detection'|'classification'|'rule-based';
export const stageLabel=(stage:string)=>stage==='detection'||stage==='ml'?'ML detection':stage==='classification'?'Classification':stage==='rule-based'?'HALCON rules':stage;
export const executionLabel=(mode:string)=>mode==='parallel'?'Run in parallel':mode==='filter'?'Stop on NOK':'Run in order';
export interface PipelineRecipeInput {
  name:string;
  description:string;
  pipeline:{inspection_pipeline:PipelineStage[];pipeline_execution:PipelineExecution;detection_profile?:'standard'|'tiled'};
}
export interface PipelineRecipe extends PipelineRecipeInput {id:string;created_at:string;created_by:string}
export interface RecipeDocument {format:'bv4cam-inspection-pipeline';version:1|2;recipe:PipelineRecipeInput}
export interface RecipePreview {
  current_order:PipelineStage[]; current_policy:string; recipe_order:PipelineStage[]; recipe_policy:string;
  models:Record<string,Record<string,{previous:unknown;next:unknown}>>;
  cameras:{camera:string;previous:Record<string,number|boolean>;next:Record<string,number|boolean>}[];
}
export interface HistoryFilters {dataset_id?:string;status?:'OK'|'NOK'|'WARN';defect?:string;engine?:string;since?:string;until?:string;wt_index?:number;limit?:number;offset?:number}
export interface HistoryItem {dataset_id:string;sample_id:string;created_at:string;wt_index:number;position:number;status:'OK'|'NOK'|'WARN';defect_names:string[];engines:string[];elapsed_ms:number|null}
export interface HistoryPage {items:HistoryItem[];total:number;limit:number;offset:number;summary:{inspected:number;ok:number;nok:number;warn:number;defect_counts:Record<string,number>;invalid_rows:number;pending_rows:number;unreadable_files:number}}
export interface BackupValidation {valid:boolean;format:string;created_at:string;file_count:number;total_bytes:number;contains_accounts:boolean;contains_history:boolean;restorable:false;exclusions:string[];warnings:string[]}
export interface RetentionPreview {mode:'preview-only';older_than_days:number;cutoff:string;eligible:{dataset_id:string;created_at:string;sample_count:number;image_count:number;result_count:number;managed_bytes:number;external_inputs_retained:boolean}[];dataset_count:number;managed_bytes:number;warnings:string[];invalid_catalogs:number}
const historyQuery=(filters:HistoryFilters)=>{const query=new URLSearchParams();for(const [key,value] of Object.entries(filters))if(value!==undefined&&value!=='')query.set(key,String(value));return query.toString()};
export interface DiagnosticStage {
  model:string;selected:boolean;status:'ready'|'unavailable'|'unverified';configuration_valid:boolean;
  model_file_present:boolean|null;runtime_available:boolean|null;channels:string[];
  device:string|null;revision:string|null;message:string;
}
export interface DiagnosticLane {
  workers:number;capacity:number;submitted:number;completed:number;failed:number;
  running:number;queued:number;waiting:number;last_execution_ms:number;last_queue_ms:number;
}
export interface DiagnosticStorage {
  purpose:'data'|'output'|'recording';path:string;exists:boolean;is_directory:boolean;writable:boolean;
  free_bytes:number|null;total_bytes:number|null;free_percent:number|null;reserve_bytes:number;
  status:'ready'|'warning'|'error';message:string;
  write_tested?:boolean;
}
export interface WorkstationDiagnostics {
  generated_at:string;
  application:{service:string;backend_version:string;python_version:string;platform:string;architecture:string;uptime_seconds:number};
  pipeline:{order:PipelineStage[];execution:PipelineExecution;ready:boolean;stages:DiagnosticStage[]};
  inference:{active_frames:number;resetting:boolean;cleanup_error:boolean;lanes:Record<string,DiagnosticLane>};
  recording:{active:boolean;scheduled:boolean;queue_available:boolean;pending_lenses:number;failed_lenses:number;queue_capacity:number;saved_lenses:number;saved_images:number;last_saved_at:string|null};
  storage:DiagnosticStorage[];
  hardware:{camera_connections:number;production_trigger_ready:boolean;acquisition_mode:string};
  warnings:string[];
}

export const workstationApi={
  retentionPreview:(days:number)=>request<RetentionPreview>(`/maintenance/retention?older_than_days=${days}`),
  validateBackup:(file:File)=>{const form=new FormData();form.append('file',file);return request<BackupValidation>('/maintenance/backup/validate',{method:'POST',body:form},120000)},
  history:(filters:HistoryFilters)=>request<HistoryPage>(`/inspection-history?${historyQuery(filters)}`,undefined,120000),
  historyExportUrl:(filters:HistoryFilters)=>`${API}/inspection-history/export?${historyQuery(filters)}`,
  recipes:()=>request<{recipes:PipelineRecipe[];maximum:number}>('/config/inspection-recipes'),
  createRecipe:(recipe:PipelineRecipeInput)=>request<PipelineRecipe>('/config/inspection-recipes',{method:'POST',body:JSON.stringify(recipe)}),
  snapshotRecipe:(recipe:PipelineRecipeInput)=>request<PipelineRecipe>('/config/inspection-recipes/snapshot',{method:'POST',body:JSON.stringify(recipe)},180000),
  previewRecipe:(id:string)=>request<RecipePreview>(`/config/inspection-recipes/${encodeURIComponent(id)}/preview`,{},180000),
  importRecipe:(document:RecipeDocument)=>request<PipelineRecipe>('/config/inspection-recipes/import',{method:'POST',body:JSON.stringify(document)}),
  exportRecipe:(id:string)=>request<RecipeDocument>(`/config/inspection-recipes/${encodeURIComponent(id)}/export`),
  deleteRecipe:(id:string)=>request<{deleted:string}>(`/config/inspection-recipes/${encodeURIComponent(id)}`,{method:'DELETE'}),
  activateRecipe:(id:string)=>request<MachineSettings>(`/config/inspection-recipes/${encodeURIComponent(id)}/activate`,{method:'POST'},180000),
  diagnostics:()=>request<WorkstationDiagnostics>('/diagnostics/status'),
  checkStorage:()=>request<{checked_at:string;storage:DiagnosticStorage[]}>('/diagnostics/storage/check',{method:'POST'}),
  retryRecordings:()=>request<{retried_lenses:number;pending_lenses:number;failed_lenses:number}>('/diagnostics/recording/retry',{method:'POST'}),
  diagnosticBundleUrl:()=>`${API}/diagnostics/bundle`,
  changePassword:(current_password:string,new_password:string)=>request<{changed:boolean}>('/auth/password',{method:'POST',body:JSON.stringify({current_password,new_password})}),
};

export async function createMetadataBackup(){
  return downloadWorkstationFile('/maintenance/backup',`BV4CAM-metadata-${new Date().toISOString().slice(0,10)}.zip`,'POST');
}

export async function exportHistoryCsv(filters:HistoryFilters){
  return downloadWorkstationFile(`/inspection-history/export?${historyQuery(filters)}`,'inspection-history.csv');
}

async function downloadWorkstationFile(path:string,filename:string,method='GET'){
  const controller=new AbortController();const timer=window.setTimeout(()=>controller.abort(),120000);
  try{
    const response=await fetch(`${API}${path}`,{method,headers:{'Content-Type':'application/json'},signal:controller.signal,cache:'no-store'});
    if(!response.ok){const value=await response.json().catch(()=>({detail:`Download failed (${response.status})`}));throw Error(typeof value.detail==='string'?value.detail:'Unable to create download. Check workstation diagnostics.')}
    const url=URL.createObjectURL(await response.blob());const link=document.createElement('a');link.href=url;link.download=filename;document.body.append(link);link.click();link.remove();window.setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(error){if(error instanceof DOMException&&error.name==='AbortError')throw Error('Download timed out. Check the workstation connection and storage.');throw error;
  }finally{window.clearTimeout(timer)}
}

export function downloadJson(value:unknown,filename:string){
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
  const link=document.createElement('a');link.href=url;link.download=filename;document.body.append(link);link.click();link.remove();
  window.setTimeout(()=>URL.revokeObjectURL(url),1000);
}

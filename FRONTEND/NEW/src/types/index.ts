import type {PipelineStage} from '@/lib/workstation';

export type DefectOverlayOverlap = 'show-both' | 'prefer-last';
export interface InspectionOverlaySettings {
  inspection_pipeline?: PipelineStage[] | null;
  defect_overlay_overlap?: DefectOverlayOverlap;
}

export type Status='OK'|'NOK'|'WARN'|'IDLE';
export type Role='NoUser'|'Operator'|'Tester'|'Service'|'Administrator'|'Superuser';
export interface DatasetSummary{id:string;name:string;source_type:string;source_path:string;sample_count:number;image_count:number;categories:Record<string,number>;channels:Record<string,number>;created_at:string}
export interface ImageRecord{channel:string;filename:string;relative_path:string;absolute_path:string}
export interface Sample{id:string;position:number;wt_index:number;category:string;base_name:string;metadata:{image_no?:string;machine?:string;code?:string;defect_label?:string;u_index?:string;event_id?:string;io_code?:string;tail_code?:string};images:Record<string,ImageRecord>}
export interface Defect{name:string;class_outcome?:'OK'|'NOK'|null;confidence:number;bbox_xywh_norm?:number[];polygon_norm?:number[][];channel?:string;overlay_channels?:('h'|'p')[]|null;source_engine?:'ml'|'rule-based'|null;severity:'minor'|'major'|'critical';tolerance?:'IT'|'AT';size_px?:number;position_text?:string;overlay_color?:string}
export interface ChannelResult{channel:string;image_path:string;status:'OK'|'NOK'|'WARN';defects:Defect[];measurements:Record<string,string|number>;engine:string;elapsed_ms:number}
export interface InspectionResult{dataset_id:string;sample_id:string;position:number;wt_index:number;category:string;status:'OK'|'NOK'|'WARN';expected_label?:string;channels:ChannelResult[];defects:Defect[];created_at:string}
export interface Job{id:string;dataset_id:string;status:'queued'|'running'|'completed'|'failed'|'cancelled';total:number;completed:number;current_sample_id?:string;finished_at?:string|null;error?:string;summary:Record<string,number>}
export interface InspectionRun extends Pick<Job, 'id' | 'status' | 'total' | 'completed' | 'summary' | 'finished_at'> {
  kind: 'batch' | 'legacy';
  started_at: string;
  resumable: boolean;
}
export interface InspectionStreamCursor {stream_id:string;sequence:number}
export interface LiveInspectionSnapshot extends InspectionStreamCursor {type:'snapshot';current_job_id?:string|null;job:Job|null;results:InspectionResult[]}
export interface InspectionHeartbeat extends InspectionStreamCursor {type:'heartbeat';current_job_id?:string|null}
export interface InspectionResync extends InspectionStreamCursor {type:'resync'}
export interface InspectionJobEvent extends InspectionStreamCursor {type:'started'|'progress'|'result'|'completed'|'failed'|'cancelled';current_job_id:string|null;job:Job;result?:InspectionResult}
export type LiveInspectionMessage=LiveInspectionSnapshot|InspectionHeartbeat|InspectionResync|InspectionJobEvent;
export interface SystemInfo{app:string;version:string;mode:'AUTO'|'SETUP';bridge:string;hardware?:{camera_connections:number;acquisition_mode:string;production_trigger_ready:boolean};settings:InspectionOverlaySettings&{station_name:string;line_name:string;installation_name:string;station_index:number;wt_capacity:number;role:Role;channel_labels:Record<string,string>;image_format:'BMP'|'TIF';output_directory?:string};session:{username:string;role:Role;logged_in:boolean}}
export interface LogRow{time:string;level:string;message:string}
export interface StorageRuntime{active:boolean;started_at?:string;saved_lenses:number;saved_images:number;event_count:number;position_counts:Record<string,number>;error_counts:Record<string,number>;last_saved_at?:string;reason:string;schedule_key?:string;window_key?:string;schedule_event_index?:number;interval_index?:number;window_saved_lenses?:number;count_complete?:boolean}
export interface ErrorClass{key:string;label:string;color:string;symbol:string;severity:string}
export interface StatusSymbol{key:string;label:string;color:string;symbol:string;match_terms?:string[];color_from_status?:Status;outcome?:'OK'|'NOK'}
export interface StatusSymbolLegend{statuses:StatusSymbol[];defects:StatusSymbol[];fallback_defect:StatusSymbol}
export interface FocusMetric{key:string;label:string;value:number|null;status:'green'|'yellow'|'red'|'unavailable';optimum:[number,number];acceptable:[number,number];reason?:string|null}
export interface RegistrationTransform{channel:string;tx_px:number;ty_px:number;rotation_deg:number;scale:number;um_per_pixel:number}
export interface RegistrationResult{camera_head:number;dataset_id:string;sample_id:string;transforms:RegistrationTransform[];created_at:string;user:string;calibration_status?:string;note?:string}
export type RegistrationMethod='global'|'optical';
export interface RegistrationMeasurement{
  channel:'h'|'d'|'n'|'p';model:string;detected_boxes:number;matched_boxes:number;held_out_boxes:number;
  before_rmse_px:number|null;held_out_rmse_px:number|null;held_out_p95_px:number|null;held_out_max_px:number|null;
  held_out_edges_rmse_px:number|null;fitted_rmse_px:number|null;dx_px:number;dy_px:number;
  rotation_deg:number;scale_x:number;scale_y:number;
}
export interface CameraCalibration{
  run_id:string;camera_head:number;dataset_id:string;sample_id:string;method:RegistrationMethod;
  calibration_status:'measured-grid';width:number;height:number;channels:RegistrationMeasurement[];
  created_at:string;camera_serials:Record<string,string>;
}
export interface LiveRegistrationVerification{
  run_id:string;captured_at:string;measurements:{channel:string;matched_boxes:number;rmse_px:number;max_px:number}[];
}

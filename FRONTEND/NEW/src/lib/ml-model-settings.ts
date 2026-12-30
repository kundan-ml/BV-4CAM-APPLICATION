export type MLModelType='detection'|'classification';
export type DetectionProfile='standard'|'tiled';
export type MLConfigurationType=MLModelType|'detection-tiled';
export type Illumination='h'|'d'|'n'|'p';
export interface CommonModelConfig{
  python_executable:string;model_path:string;worker_timeout_seconds:number;
  channels:Illumination[];device:string;
}
export interface DetectionConfig extends CommonModelConfig{
  cpu_threads:number;
  image_size:number;confidence:number;iou:number;augment:boolean;half:boolean;
  square_input:boolean;
  tile_height:number;tile_width:number;tile_merge_iou:number;
  max_detections:number;no_detection_status:'OK'|'WARN'|'NOK';class_order:string[];
  pass_classes:string[];fail_classes:string[];thresholds:Record<string,number>;
  paired_illuminations?:boolean;
  illumination_thresholds?:Partial<Record<'h'|'p',Record<string,number>>>;
  debug_predictions?:boolean;
}
export interface ClassificationConfig extends CommonModelConfig{
  device:'cpu'|'auto'|'0';image_height:number;image_width:number;
  image_mean:number;image_std_dev:number;intra_op_threads:number;
  low_confidence_policy:'class'|'WARN';
  expected_output_classes:number;class_mapping_confirmed:boolean;
  classes:{code:string;label:string;threshold:number;outcome:'OK'|'NOK'}[];
}
export type ModelConfiguration=
  |{model_type:'detection'|'detection-tiled';revision:string;config:DetectionConfig}
  |{model_type:'classification';revision:string;config:ClassificationConfig};

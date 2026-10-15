import type {InspectionResult,StatusSymbol,StatusSymbolLegend} from '@/types';

/** Failed inference remains a WARN API result, but must never look like an ordinary defect. */
export function isInspectionError(result:InspectionResult|null|undefined):boolean{
  return Boolean(result?.channels.some(channel=>
    channel.measurements.error_code==='TEST_ERROR'||channel.measurements.inspection_error
  )||result?.defects.some(defect=>/^inspection error\b/i.test(defect.name)));
}

export function inspectionResultLabel(result:InspectionResult|null|undefined):string{
  return isInspectionError(result)?'Inspection error':result?.status||'WAITING';
}

export function inspectionErrorSymbol(legend:StatusSymbolLegend|null|undefined):StatusSymbol{
  const configured=legend?.defects.find(item=>item.key==='inspection-error');
  return configured?{...configured,label:'Inspection error'}:
    {key:'inspection-error',label:'Inspection error',color:'#f43f5e',symbol:'!'};
}

export type CanvasView={scale:number;x:number;y:number};
export type SavedCanvasView={scale:number;centerX:number;centerY:number;imageWidth?:number;imageHeight?:number};
type Size={width:number;height:number};

export const CANVAS_VIEW_STORAGE_KEY='lens-inspection-canvas-views-v1';
// Remember gestures immediately, including a channel switch before the storage debounce.
const rememberedViews=new Map<string,SavedCanvasView>();

export function sampleCanvasViewKey(datasetId:string,sampleId:string):string{
  return `lens:${JSON.stringify([datasetId,sampleId])}`;
}

function validSavedView(value:unknown):value is SavedCanvasView{
  if(!value||typeof value!=='object')return false;
  const saved=value as SavedCanvasView;
  return Number.isFinite(saved.scale)&&saved.scale>0&&Number.isFinite(saved.centerX)&&Number.isFinite(saved.centerY)
    &&(saved.imageWidth===undefined||(Number.isFinite(saved.imageWidth)&&saved.imageWidth>0))
    &&(saved.imageHeight===undefined||(Number.isFinite(saved.imageHeight)&&saved.imageHeight>0));
}

export function readCanvasView(key:string,legacyImageUrl?:string):SavedCanvasView|null{
  const remembered=rememberedViews.get(key);if(remembered)return remembered;
  try{
    const views=JSON.parse(localStorage.getItem(CANVAS_VIEW_STORAGE_KEY)||'{}');
    const saved=views?.[key]??(legacyImageUrl?views?.[legacyImageUrl]:undefined);
    if(validSavedView(saved)){rememberedViews.set(key,saved);return saved}
  }catch{/* Storage may be unavailable; gestures still work for this session. */}
  return null;
}

export function rememberCanvasView(key:string,saved:SavedCanvasView):void{
  if(key&&validSavedView(saved))rememberedViews.set(key,saved);
}

export function persistCanvasView(key:string,saved:SavedCanvasView):void{
  if(!key||!validSavedView(saved))return;
  try{
    const parsed=JSON.parse(localStorage.getItem(CANVAS_VIEW_STORAGE_KEY)||'{}');
    const views=parsed&&typeof parsed==='object'&&!Array.isArray(parsed)?parsed:{};
    views[key]=saved;localStorage.setItem(CANVAS_VIEW_STORAGE_KEY,JSON.stringify(views));
  }catch{/* Keep the in-memory view if storage is full or disabled. */}
}

export function saveCanvasView(view:CanvasView,viewport:Size,image:Size):SavedCanvasView{
  return {scale:view.scale,centerX:(viewport.width/2-view.x)/view.scale,centerY:(viewport.height/2-view.y)/view.scale,imageWidth:image.width,imageHeight:image.height};
}

/** Keep the same displayed width and normalized image center across illuminations/resolutions. */
export function restoreCanvasView(saved:SavedCanvasView,viewport:Size,image:Size):CanvasView{
  const ratio=saved.imageWidth?saved.imageWidth/image.width:1;
  const scale=saved.imageWidth?saved.scale*ratio:Math.max(.025,Math.min(12,saved.scale));
  const centerX=saved.centerX/ratio;
  const centerY=saved.imageHeight?saved.centerY/saved.imageHeight*image.height:saved.centerY/ratio;
  return {scale,x:viewport.width/2-centerX*scale,y:viewport.height/2-centerY*scale};
}

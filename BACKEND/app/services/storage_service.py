from __future__ import annotations
import hashlib, json, math, shutil, threading, uuid
import logging
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, TiffImagePlugin
from app.core.config import settings
from app.models.schemas import DatasetManifest, DefectPrediction, SampleInspection, SampleRecord
from app.services import system_state as state
from app.services.status_legend import get_status_legend
from app.services.storage_schedule import current_slot
from app.services.tray_layout import get_tray_layout
from app.services import statistics_service

_lock = threading.RLock()

def _warn(message:str):
    try:state.add_log("warning",message)
    except OSError:logging.getLogger(__name__).warning(message)

def validate_start():
    f=state.IMAGE_FILTERS
    if not f.storage_path.strip() or f.storage_path.strip().lower().startswith("c:"):
        raise ValueError("Choose a server storage path outside the C: drive")
    if not any(1<=p<=get_tray_layout()["images_per_tray"] for p in f.positions):raise ValueError("Select at least one current tray position")
    if any(p>get_tray_layout()["images_per_tray"] for p in f.positions):raise ValueError("Selected positions exceed the current tray capacity; save the updated position filter first")
    if not f.result_types:raise ValueError("Select at least one inspection result")
    if f.storage_mode=="per-error" and not f.error_classes:raise ValueError("Select at least one defect class for per-error storage")


def _target_root() -> Path:
    raw=Path(state.IMAGE_FILTERS.storage_path).expanduser()
    if not raw.is_absolute():
        prefix=Path(settings.storage_root)
        # The default ./storage/optimization already contains STORAGE_ROOT.
        relative=Path("optimization") if raw==Path("storage/optimization") else raw.relative_to(prefix) if not prefix.is_absolute() and raw.is_relative_to(prefix) else raw
        raw=settings.storage_path/relative
    raw.mkdir(parents=True,exist_ok=True)
    return raw

def _flush_pending():
    r=state.STORAGE_RUNTIME
    spool=(settings.storage_path/"optimization_pending").resolve()
    remaining=[]
    for entry in r.pending_images:
        source=Path(entry["source"]).resolve()
        if not source.is_relative_to(spool):raise ValueError("Invalid image storage staging path")
        target=Path(entry["destination"])
        try:
            target.parent.mkdir(parents=True,exist_ok=True)
            if source.exists():shutil.move(str(source),str(target))
            elif target.is_file():
                # A previous transfer may have completed before journal saving.
                if target.suffix.lower()==".json":json.loads(target.read_text(encoding="utf-8"))
                else:
                    with Image.open(target) as image:image.verify()
            else:raise FileNotFoundError("Pending image is missing from both staging and destination")
        except (OSError,ValueError):
            remaining.append(entry)
    r.pending_images=remaining
    if remaining:raise OSError("Some optimization images could not be transferred. Check the server storage path")

def _clear_information():
    state.IMAGE_FILTERS.storage_information=""
    state.save_model("image_filters.json",state.IMAGE_FILTERS)

def start(reason:str="manual"):
    with _lock:
        validate_start();_flush_pending();_target_root()
        r=state.STORAGE_RUNTIME
        r.active=True; r.started_at=datetime.now(timezone.utc); r.saved_lenses=0; r.saved_images=0; r.event_count+=1; r.position_counts={}; r.error_counts={}; r.reason=reason
        r.window_saved_lenses=0;r.count_complete=False;r.window_key="";r.schedule_key=""
        if state.IMAGE_FILTERS.recurring.enabled:
            r.active=False
            r.schedule_key=hashlib.sha256(state.IMAGE_FILTERS.recurring.model_dump_json().encode()).hexdigest()[:16]
            _tick_locked(datetime.now())
        state.save_model("storage_runtime.json",r); state.add_log("info",f"Image storage started ({reason})"); return r

def stop(reason:str="manual"):
    with _lock:
        _flush_pending()
        r=state.STORAGE_RUNTIME;r.active=False;r.reason=reason;r.schedule_key="";r.window_key=""
        state.IMAGE_FILTERS.recurring.enabled=False
        _clear_information()
        state.save_model("storage_runtime.json",r); state.add_log("info",f"Image storage stopped ({reason})"); return r

def _tick_locked(now:datetime):
    f=state.IMAGE_FILTERS;r=state.STORAGE_RUNTIME
    if not f.recurring.enabled:
        if r.schedule_key:
            _flush_pending();r.active=False;r.schedule_key="";r.window_key="";r.reason="recurring storage disabled"
        return
    # Saving a schedule configures it; only Start/Arm may enable capture.
    if not r.schedule_key and not r.active:return
    try:validate_start()
    except ValueError as error:
        r.active=False;r.reason=str(error);return
    key=hashlib.sha256(f.recurring.model_dump_json().encode()).hexdigest()[:16]
    if key!=r.schedule_key:
        _flush_pending();r.schedule_key=key;r.window_key="";r.count_complete=False;r.saved_lenses=0;r.saved_images=0
    slot,ended=current_slot(f.recurring,now)
    if ended:
        _flush_pending();r.active=False;r.schedule_key="";r.window_key="";r.reason="recurring series completed";f.recurring.enabled=False;_clear_information();return
    if slot is None:
        if r.active:_flush_pending()
        r.active=False;r.reason="waiting for scheduled storage";return
    window=f"{key}:{slot.event}:{slot.interval}"
    if window!=r.window_key:
        _flush_pending();r.window_key=window;r.window_saved_lenses=0;r.position_counts={};r.error_counts={};r.count_complete=False
        r.schedule_event_index=slot.event;r.interval_index=slot.interval;r.event_count=slot.event
        r.started_at=slot.start.astimezone(timezone.utc);r.reason="recurring storage"
    r.active=not r.count_complete

def tick(now:datetime|None=None):
    with _lock:
        before=state.STORAGE_RUNTIME.model_dump_json()
        _tick_locked(now or datetime.now())
        if before!=state.STORAGE_RUNTIME.model_dump_json():state.save_model("storage_runtime.json",state.STORAGE_RUNTIME)

def _selected_defect_keys(result:SampleInspection)->set[str]:
    """Map HALCON defect names to the operator-managed legend keys.

    The image-filter screen stores stable JSON keys, while HALCON returns its
    human-readable names. Keeping the mapping here makes the filter, tray
    history, and WT View use the same editable legend definition.
    """
    names={defect.name.casefold() for defect in result.defects}
    keys:set[str]=set()
    legend=get_status_legend()
    for entry in legend.get("defects",[]):
        if not isinstance(entry,dict):
            continue
        key=entry.get("key")
        terms=entry.get("match_terms",[])
        if isinstance(key,str) and any(
            isinstance(term,str) and term.casefold() in name
            for term in terms for name in names
        ):
            keys.add(key)
    # Preserve compatibility with filter settings saved before legend keys
    # were introduced, where raw HALCON defect labels were stored.
    keys.update(defect.name for defect in result.defects)
    return keys

def _matches(sample:SampleRecord,result:SampleInspection)->bool:
    f=state.IMAGE_FILTERS
    if sample.position not in f.positions:return False
    if result.status not in f.result_types:return False
    if f.error_classes:
        if not _selected_defect_keys(result).intersection(f.error_classes):return False
    return True

def _encode_image(src:Path,dst:Path,metadata:dict):
    fmt=state.SYSTEM_SETTINGS.image_format
    if fmt=="BMP":
        with Image.open(src) as im:
            if im.mode.startswith("I;16") or im.mode=="I":
                im=im.convert("I").point(lambda value:value/256).convert("L")
            elif im.mode not in {"1","L","P","RGB"}:im=im.convert("RGB")
            im.save(dst,"BMP")
        return dst
    with Image.open(src) as im:
        info=TiffImagePlugin.ImageFileDirectory_v2()
        if hasattr(im,"tag_v2"):
            for tag in (270,315,33432,40091,40092,40093,40094,40095):
                if tag in im.tag_v2:info[tag]=im.tag_v2[tag]
        previous=info.get(270)
        try:source_metadata=json.loads(previous) if isinstance(previous,str) else {}
        except ValueError:source_metadata={"source_description":previous}
        info[270]=json.dumps({**(source_metadata if isinstance(source_metadata,dict) else {}),**metadata},ensure_ascii=False)
        info[40095]=(metadata.get("storage_information","")+"\0").encode("utf-16le");info.tagtype[40095]=1
        im.save(dst,"TIFF",tiffinfo=info)
    return dst

def _save_image(src:Path,dst_base:Path,metadata:dict):
    dst=dst_base.with_suffix(".bmp" if state.SYSTEM_SETTINGS.image_format=="BMP" else ".tif")
    temporary=dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.tmp")
    try:
        _encode_image(src,temporary,metadata)
        temporary.replace(dst)
    finally:temporary.unlink(missing_ok=True)
    return dst

def _save_annotated(src:Path,dst:Path,defects:list[DefectPrediction]):
    with Image.open(src) as source:
        image=source.convert("I").point(lambda value:value/256).convert("RGB") if source.mode.startswith("I;16") or source.mode=="I" else source.convert("RGB")
        draw=ImageDraw.Draw(image)
        width,height=image.size
        stroke=max(2,round(min(width,height)/500))
        font=ImageFont.load_default(size=max(12,round(min(width,height)/70)))
        missing=[]
        def point(x:float,y:float):return (max(0,min(width-1,round(x*width))),max(0,min(height-1,round(y*height))))
        for defect in defects:
            color="#ff5252"
            if defect.overlay_color:
                try:Image.new("RGB",(1,1),defect.overlay_color);color=defect.overlay_color
                except ValueError:pass
            polygon=defect.polygon_norm
            box=defect.bbox_xywh_norm
            anchor=None
            if polygon and len(polygon)>=3 and all(len(p)==2 and all(math.isfinite(v) for v in p) for p in polygon):
                points=[point(*p) for p in polygon]
                draw.line(points+[points[0]],fill=color,width=stroke)
                anchor=min(points,key=lambda p:(p[1],p[0]))
            if box and len(box)==4 and all(math.isfinite(v) for v in box) and box[2]>0 and box[3]>0:
                x,y,w,h=box;left,top=point(x,y);right,bottom=point(x+w,y+h)
                draw.rectangle((left,top,right,bottom),outline=color,width=stroke)
                anchor=(left,top)
            if anchor:
                label=defect.name
                bounds=draw.textbbox((0,0),label,font=font)
                draw.text((min(anchor[0],max(0,width-(bounds[2]-bounds[0])-4)),max(0,anchor[1]-(bounds[3]-bounds[1])-8)),label,font=font,fill=color,stroke_width=1)
            else:missing.append(defect.name)
        # Never invent locations for HALCON results without geometry.
        if missing:draw.text((8,8),"No geometry: "+", ".join(dict.fromkeys(missing)),font=font,fill="#ffb454")
        image.save(dst,"PNG")
    return dst

def _maybe_store(manifest:DatasetManifest,sample:SampleRecord,result:SampleInspection):
    _tick_locked(datetime.now())
    r=state.STORAGE_RUNTIME
    if not r.active or not _matches(sample,result): return []
    f=state.IMAGE_FILTERS
    if f.storage_mode=="per-position" and r.position_counts.get(str(sample.position),0)>=f.image_count:return []
    if f.storage_mode=="per-error" and not any(r.error_counts.get(key,0)<f.image_count for key in _selected_defect_keys(result)&set(f.error_classes)):return []
    stamp=(r.started_at or datetime.now(timezone.utc)).strftime("%Y%m%d_%H%M%S_%f")
    root=_target_root()/datetime.now().strftime("%Y-%m-%d")/f"event_{r.event_count:04d}_{stamp}_interval_{r.interval_index:04d}"
    spool=settings.storage_path/"optimization_pending";spool.mkdir(parents=True,exist_ok=True);saved=[]
    previous_pending=list(r.pending_images);staged_paths=[]
    # Render the complete lens result on every illumination. Normalized
    # geometry scales to each frame; source channel remains in the sidecar.
    overlay_defects=[];seen=set()
    for defect in [*result.defects,*(defect for channel in result.channels for defect in channel.defects)]:
        key=defect.model_dump_json()
        if key not in seen:seen.add(key);overlay_defects.append(defect)
    try:
        for ch,rec in sample.images.items():
            src=Path(rec.absolute_path); base=root/f"{r.saved_lenses+1:06d}_{Path(sample.base_name.replace(chr(92),'/')).name}.{ch}"
            meta={"dataset":manifest.name,"sample_id":sample.id,"position":sample.position,"result":result.status,"channel":ch,"storage_information":state.IMAGE_FILTERS.storage_information,"inspected_at":result.created_at.isoformat(),"saved_at":datetime.now(timezone.utc).isoformat(),"installation":state.SYSTEM_SETTINGS.installation_name,"station":state.SYSTEM_SETTINGS.station_name,"user":state.SESSION.username}
            channel_result=next((item for item in result.channels if item.channel==ch),None)
            defects=channel_result.defects if channel_result else [item for item in result.defects if item.channel==ch]
            meta.update({"defects":[item.model_dump(mode="json") for item in defects],"overlay_defects":[item.model_dump(mode="json") for item in overlay_defects],"overlay_scope":"all-illuminations","inspection":result.model_dump(mode="json")})
            filename=base.name
            def journal(staged:Path,destination:Path):
                r.pending_images.append({"source":str(staged),"destination":str(destination)})
                state.save_model("storage_runtime.json",r)
            staged=spool/(uuid.uuid4().hex+src.suffix);staged_paths.append(staged)
            with Image.open(src) as original:original.verify()
            shutil.copy2(src,staged)
            destination=root/"raw"/(filename+src.suffix)
            journal(staged,destination);saved.append(str(destination))
            annotated=spool/(uuid.uuid4().hex+".png");staged_paths.append(annotated)
            _save_annotated(src,annotated,overlay_defects)
            journal(annotated,root/"defects"/(filename+".png"))
            sidecar=spool/(uuid.uuid4().hex+".json");staged_paths.append(sidecar)
            sidecar.write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding="utf-8")
            journal(sidecar,root/"defects"/(filename+".json"))
    except Exception:
        # Roll back this lens only, never earlier pending transfers or uploads.
        for staged in staged_paths:staged.unlink(missing_ok=True)
        r.pending_images=previous_pending
        try:state.save_model("storage_runtime.json",r)
        except OSError:_warn("Unable to persist rollback of optimization staging; check storage permissions")
        raise
    # Keep the recoverable staging journal, but publish each completed lens
    # immediately rather than waiting for a quota or a manual Stop.
    _flush_pending()
    r.saved_lenses+=1; r.saved_images+=len(saved); r.last_saved_at=datetime.now(timezone.utc)
    r.window_saved_lenses+=1
    r.position_counts[str(sample.position)]=r.position_counts.get(str(sample.position),0)+1
    matching_keys=_selected_defect_keys(result)
    for key in matching_keys:r.error_counts[key]=r.error_counts.get(key,0)+1
    f=state.IMAGE_FILTERS
    done=False
    if f.storage_mode=="total":done=r.window_saved_lenses>=f.image_count
    elif f.storage_mode=="per-position":done=all(r.position_counts.get(str(p),0)>=f.image_count for p in f.positions if p<=get_tray_layout()["images_per_tray"])
    elif f.storage_mode=="per-error" and f.error_classes:done=all(r.error_counts.get(e,0)>=f.image_count for e in f.error_classes)
    if done:
        _flush_pending();r.active=False;r.reason="count reached";r.count_complete=True
        if not f.recurring.enabled:_clear_information()
    state.save_model("storage_runtime.json",r)
    return saved

def maybe_store(manifest:DatasetManifest,sample:SampleRecord,result:SampleInspection,*,skip_images:bool=False):
    if manifest.source_type!="setup-upload":
        try:statistics_service.record(result)
        except (OSError,ValueError,KeyError,TypeError) as error:_warn(f"Optional inspection statistics could not be saved: {error}")
    # Failed inference/input rows still count in inspection statistics. They
    # must not reopen unreadable images or consume an optimization quota.
    if skip_images:return []
    with _lock:return _maybe_store(manifest,sample,result)

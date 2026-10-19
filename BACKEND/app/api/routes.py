from __future__ import annotations
import asyncio, csv, io, json, math, shutil, statistics, tempfile, uuid, zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal
from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError
from app.core.config import settings
from app.models.schemas import *
from app.services.catalog import get_sample, list_manifests, load_manifest, scan_dataset
from app.services.image_previews import get_image_preview
from app.services.halcon_adapter import BRIDGE, inspect_frame_paths, inspect_sample
from app.services.frame_inspection import frame_transaction, run_frame_step
from app.services.user_store import authenticate, create_user
from app.services.tray_layout import get_tray_layout, set_images_per_tray
from app.services.status_legend import get_status_legend, update_status_legend
from app.services.jobs import (
    JOBS, TASKS, SUBSCRIBERS, LIVE_SUBSCRIBERS, cancel_job, get_results, history_cleared,
    live_snapshot, new_job, publish_single_inspection, start_job,
)
from app.services import system_state as state
from app.services import storage_service, registration_service
from app.services.report_service import make_data_package
from app.services.focus_checks import configuration_payload as focus_configuration_payload, evaluate as evaluate_focus, validate_config as validate_focus_config
from app.services.bv_scripts import available_scripts, validate_requested_script
from app.services.settings_service import persist_settings, timeout_schedule, validate_camera_system
from app.api.upload_route import FolderUploadRoute
from app.api.chunk_uploads import create_chunk_upload_router

router=APIRouter(prefix="/api/v1")
folder_upload_router=APIRouter(route_class=FolderUploadRoute)

ERROR_CLASSES=[
    ErrorClass(key="bubble",label="Bubble",color="#3b82f6",symbol="●"),
    ErrorClass(key="star-crack",label="Star Crack",color="#f97316",symbol="✦"),
    ErrorClass(key="edge-error",label="Edge error",color="#d946ef",symbol="◖"),
    ErrorClass(key="bump-crosslinking",label="Bump with crosslinking",color="#ec4899",symbol="●"),
    ErrorClass(key="crack",label="Crack",color="#ef4444",symbol="╱"),
    ErrorClass(key="roadmaps",label="Roadmaps",color="#d4a017",symbol="≋"),
    ErrorClass(key="inclusion",label="Inclusion",color="#67e8f9",symbol="◆"),
    ErrorClass(key="under-dosed",label="Under-dosed KL",color="#38bdf8",symbol="◌"),
    ErrorClass(key="surface",label="Surface defects",color="#fb7185",symbol="◍"),
    ErrorClass(key="material-foam",label="Material foam",color="#c2b280",symbol="○"),
    ErrorClass(key="printing",label="Printing errors",color="#14b8a6",symbol="▣"),
    ErrorClass(key="pseudo",label="Pseudo errors",color="#f472b6",symbol="P",severity="WARN"),
    ErrorClass(key="ml-pseudo",label="ML pseudo error",color="#20b2aa",symbol="ML",severity="WARN"),
]
HISTORY_SYMBOLS=[
    {"key":"OK","label":"OK","symbol":"●","color":"#35dd83"},
    {"key":"OK_SCM","label":"OK (SCM corrected)","symbol":"◉","color":"#35dd83"},
    {"key":"LENS_MISSING","label":"KL not found","symbol":"●","color":"#ef4444"},
    {"key":"NOT_INFLATED","label":"Not inflated","symbol":"◐","color":"#ef4444"},
    {"key":"ILLUMINATION","label":"Illumination error","symbol":"L","color":"#111827"},
    {"key":"RECORDING","label":"Recording error","symbol":"E","color":"#111827"},
    {"key":"NO_PARAMS","label":"No test parameters","symbol":"P","color":"#111827"},
    {"key":"NO_JOB","label":"No verification task","symbol":"×","color":"#e5e7eb"},
    {"key":"TEST_ERROR","label":"Test error","symbol":"!","color":"#ef4444"},
    {"key":"LENS_ERROR","label":"Error on lens","symbol":"●","color":"#ef4444"},
]

def _manifest(id):
    try:return load_manifest(id)
    except FileNotFoundError as exc:raise HTTPException(404,str(exc)) from exc

def _sample(ds,sid):
    try:return get_sample(ds,sid)
    except FileNotFoundError as exc:raise HTTPException(404,str(exc)) from exc

def _normalize_scan_root(root: Path) -> Path:
    direct_bmps = list(root.glob("*.bmp")); dirs = [p for p in root.iterdir() if p.is_dir()] if root.exists() else []
    if not direct_bmps and len(dirs) == 1 and any(dirs[0].rglob("*.bmp")):return dirs[0]
    return root

router.include_router(create_chunk_upload_router(_normalize_scan_root))

def _require(role:str):
    if not state.can(role):raise HTTPException(403,f"{role} permission required; current role is {state.SESSION.role}")

def _require_setup():
    if state.MODE!="SETUP":raise HTTPException(409,"This function is only available in SETUP mode")

def _channel_name(ch:str)->str:return state.SYSTEM_SETTINGS.channel_labels.get(ch,ch.upper())

def _metric_color(value:float,limit:MetricLimit)->str:
    if limit.optimum_min<=value<=limit.optimum_max:return "green"
    if limit.acceptable_min<=value<=limit.acceptable_max:return "yellow"
    return "red"

@router.get("/health")
def health():
    bridge=getattr(BRIDGE,"version","unknown")
    return {"ok":True,"service":settings.app_name,"bridge":bridge,"halcon_ready":bridge!="dsm-halcon-unavailable","halcon_error":getattr(BRIDGE,"reason",None),"mode":state.MODE,"user":state.SESSION.model_dump()}

@router.get("/system/info")
def system_info():
    settings_payload=state.SYSTEM_SETTINGS.model_dump();settings_payload["wt_capacity"]=get_tray_layout()["images_per_tray"]
    return {"app":settings.app_name,"version":"1.0.0","mode":state.MODE,"bridge":getattr(BRIDGE,"version","unknown"),"settings":settings_payload,"session":state.SESSION.model_dump()}

@router.get("/system/capabilities")
def capabilities():
    return [x.model_dump() for x in [
        FeatureCapability(id="offline-folder",title="Offline folder / BV evaluation",implemented=True,mode="offline",notes="BMP/TIFF input, sequential DSM evaluation; exported DSM script only"),
        FeatureCapability(id="wt-history",title="WT history / ring buffer",implemented=True,mode="offline",notes="History matrix, hold, archive and icon legend"),
        FeatureCapability(id="lens-viewer",title="Lens display",implemented=True,mode="offline",notes="Canvas pan/zoom, gray value, crosshair, defects, H/D channels"),
        FeatureCapability(id="image-storage",title="Image filter & storage",implemented=True,mode="offline",notes="Filtered quotas, real BMP/TIF encoding, metadata and anchored recurrence scheduler"),
        FeatureCapability(id="registration",title="Registration",implemented=False,mode="simulated-hardware",notes="Per-head development estimates and Inbox/Outbox archives only; calibrated registration is not implemented or applied to DSM"),
        FeatureCapability(id="focus",title="Focus / Lens / Lighting / hardware jig",implemented=False,mode="offline",notes="Measured brightness, contrast and sharpness with per-channel limits; calibrated jig geometry unavailable"),
        FeatureCapability(id="camera",title="Camera system / triggerbox",implemented=False,mode="hardware-ready",notes="Validated JSON configuration and Outbox only; physical capture/write/discovery and native PFS require vendor SDK"),
        FeatureCapability(id="statistics",title="Yield and statistics",implemented=True,mode="offline",notes="Real completed-tray yield history and periodic cumulative CSV export with retention for service-owned CSV files"),
        FeatureCapability(id="plc",title="PLC automatic production control",implemented=False,mode="hardware-ready",notes="UI/API contract prepared; Beckhoff ADS mapping still requires the real PLC variable list"),
    ]]

@router.post("/auth/login",response_model=UserSession)
def login(req:LoginRequest):
    user=authenticate(req.username,req.password)
    if user is None:raise HTTPException(401,"Invalid username or password")
    state.SESSION=UserSession(username=user["username"],role=user["role"],logged_in=True);state.SYSTEM_SETTINGS.role=state.SESSION.role;state.save_model("session.json",state.SESSION);state.save_model("system_settings.json",state.SYSTEM_SETTINGS);state.add_log("info",f"User {state.SESSION.username} logged in as {state.SESSION.role}");return state.SESSION

@router.post("/auth/users",status_code=201)
def add_user(req:CreateUserRequest):
    _require("Administrator")
    try:user=create_user(req.username,req.password,req.role)
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    state.add_log("info",f"User {user['username']} created with role {user['role']} by {state.SESSION.username}")
    return user

@router.post("/auth/logout",response_model=UserSession)
def logout():
    state.SESSION=UserSession();state.save_model("session.json",state.SESSION);state.add_log("info","User logged out");return state.SESSION

@router.get("/auth/current",response_model=UserSession)
def current_user():return state.SESSION

@router.post("/system/mode")
def set_mode(req:ModeRequest):
    if req.mode=="SETUP":_require("Operator")
    state.MODE=req.mode; state.add_log("info",f"Mode changed to {req.mode}"); return {"mode":state.MODE}

@router.get("/system/settings",response_model=SystemSettings)
def get_settings():return state.SYSTEM_SETTINGS

@router.put("/system/settings",response_model=SystemSettings)
def put_settings(req:SystemSettings):
    _require_setup();_require("Service")
    try:persist_settings(settings.storage_path,req,state.SESSION)
    except OSError as exc:raise HTTPException(503,"Unable to save active settings and Settings Outbox; check storage permissions") from exc
    state.SYSTEM_SETTINGS=req
    state.add_log("info",f"General system settings updated and saved to Outbox by {state.SESSION.username}")
    return req

@router.put("/system/wt-capacity")
def put_wt_capacity(payload:dict):
    _require("Administrator")
    try:capacity=int(payload.get("capacity"))
    except (TypeError,ValueError):raise HTTPException(422,"Capacity must be an integer")
    try:layout=set_images_per_tray(capacity)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    state.SYSTEM_SETTINGS.wt_capacity=capacity;state.save_model("system_settings.json",state.SYSTEM_SETTINGS);state.add_log("info",f"WT capacity changed to {capacity}");return {"capacity":capacity,"supported":layout["supported_images_per_tray"]}

@router.get("/system/tray-layout")
def tray_layout():return get_tray_layout()

@router.get("/system/version",response_model=VersionInfo)
def version_info():
    reg=registration_service.current();bridge=getattr(BRIDGE,"version","unknown")
    # The bridge being loaded is not proof of ML, LUT or parameter versions.
    return VersionInfo(software_version="1.0.0",parameter_versions={},library_version=bridge,machine_learning_active=False,ml_model_id="",smart_cuvette_memory_active=False,last_registration=reg.get("created_at","not registered"),lookup_table="")

@router.get("/system/timeout-table")
def timeout_table():
    return timeout_schedule(state.SYSTEM_SETTINGS,int(get_tray_layout()["images_per_tray"]))

@router.get("/system/manual")
def manual():
    p=settings.manual_path
    if not p.exists():raise HTTPException(404,"Manual not bundled")
    return FileResponse(p,media_type="application/pdf",filename=p.name)

@router.get("/system/folder-structure")
def folder_structure():
    return {"main":"Oklin3-compatible development storage","folders":[{"name":"Inbox","purpose":"Quality-relevant active parameters / registration"},{"name":"Outbox","purpose":"Changed quality-relevant setup parameters awaiting transfer"},{"name":"LocalSettings","purpose":"Installation-local non quality-relevant settings"},{"name":"Logs","purpose":"System messages"},{"name":"Ringbuffer_Archives","purpose":"Archived WT history images"},{"name":"Snapshots","purpose":"Lens snapshots"},{"name":"Optimization","purpose":"Filtered image storage"}]}

@router.get("/setup/camera",response_model=CameraSettings)
def get_camera():return state.CAMERA_SETTINGS

@router.put("/setup/camera",response_model=CameraSettings)
def put_camera(req:CameraSettings):
    _require_setup();_require("Operator")
    if req.offset_x+req.width>2456 or req.offset_y+req.height>2058:raise HTTPException(422,"Width/height + offsets exceed sensor bounds")
    state.CAMERA_SETTINGS=req; state.save_model("camera_settings.json",req); state.add_log("info","Camera/triggerbox settings updated"); return req

@router.get("/setup/camera-system",response_model=CameraSystemConfig)
def get_camera_system():return state.CAMERA_SYSTEM

@router.put("/setup/camera-system",response_model=CameraSystemConfig)
def put_camera_system(req:CameraSystemConfig):
    _require_setup();_require("Operator")
    try:validate_camera_system(req)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    state.CAMERA_SYSTEM=req;state.save_model("camera_system.json",req);state.add_log("info","Camera system assignments/settings saved to development Outbox")
    out=settings.storage_path/"Outbox"/"Machine";out.mkdir(parents=True,exist_ok=True);(out/"CameraSystem.json").write_text(req.model_dump_json(indent=2),encoding="utf-8")
    return req

@router.get("/config/error-map")
def error_map():return {"lens_error_classes":[x.model_dump() for x in ERROR_CLASSES],"history_symbols":HISTORY_SYMBOLS}

@router.get("/config/status-symbol-legend")
def status_symbol_legend():
    return get_status_legend()

@router.put("/config/status-symbol-legend")
def put_status_symbol_legend(payload: dict):
    _require("Administrator")
    try:
        legend = update_status_legend(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    state.add_log("info", "Status symbol legend updated")
    return legend

@router.get("/config/image-filters",response_model=ImageFilterSettings)
def get_filters():return state.IMAGE_FILTERS

@router.put("/config/image-filters",response_model=ImageFilterSettings)
def put_filters(req:ImageFilterSettings):
    state.IMAGE_FILTERS=req; state.save_model("image_filters.json",req); state.add_log("info","Image filter/storage settings updated")
    storage_service.tick()
    return req

@router.get("/storage/state",response_model=StorageRuntime)
def storage_state():
    storage_service.tick()
    return state.STORAGE_RUNTIME

@router.post("/storage/start",response_model=StorageRuntime)
def storage_start():
    try:return storage_service.start("manual")
    except (ValueError,OSError) as error:raise HTTPException(422,str(error)) from error

@router.post("/storage/stop",response_model=StorageRuntime)
def storage_stop():
    try:return storage_service.stop("manual")
    except (ValueError,OSError) as error:raise HTTPException(422,str(error)) from error

@router.get("/logs")
def logs(limit:int=200):return {"items":state.get_logs(limit)}

@router.get("/datasets")
def datasets():
    # Setup images remain addressable by ID for Focus/Registration, but must
    # never consume a tray number or appear in inspection history.
    return [m.model_dump(mode="json",exclude={"samples"}) for m in list_manifests() if not _is_setup_dataset(m)]

def _is_setup_dataset(manifest:DatasetManifest)->bool:
    if manifest.source_type=="setup-upload":return True
    return manifest.source_type=="upload" and manifest.name in {
        f"{label} · Camera Head {head}"
        for label in ("Registration", "Focus Check") for head in range(1,5)
    }

@router.get("/datasets/local-folders")
def local_folders(path:str|None=None):
    from app.services.local_folders import list_local_folders
    _require("Operator")
    try:return list_local_folders(path)
    except PermissionError as exc:raise HTTPException(403,str(exc)) from exc
    except FileNotFoundError as exc:raise HTTPException(404,str(exc)) from exc
    except (OSError,ValueError) as exc:raise HTTPException(400,str(exc)) from exc

@router.post("/datasets/from-path",response_model=DatasetManifest)
def dataset_from_path(req:LocalPathRequest):
    if not settings.allow_arbitrary_local_paths:raise HTTPException(403,"Local path loading disabled")
    try:m=scan_dataset(Path(req.path),source_type="local-path",name=req.name); state.add_log("info",f"Loaded folder dataset {m.name} ({m.sample_count} samples)"); return m
    except FileNotFoundError as exc:raise HTTPException(404,str(exc)) from exc

@folder_upload_router.post("/datasets/upload-folder",response_model=DatasetManifest)
async def upload_folder(files:list[UploadFile]=File(...),relative_paths:list[str]=Form(...),name:str=Form("uploaded-dataset"),purpose:Literal["inspection","setup"]=Form("inspection")):
    if len(files)!=len(relative_paths):raise HTTPException(400,"files and relative_paths length mismatch")
    root=settings.storage_path/"uploads"/uuid.uuid4().hex[:12]; root.mkdir(parents=True,exist_ok=True); total=0; max_bytes=settings.max_upload_mb*1024*1024
    for file,rel in zip(files,relative_paths):
        rel_path=Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:raise HTTPException(400,f"Unsafe path {rel}")
        target=root/rel_path; target.parent.mkdir(parents=True,exist_ok=True)
        with target.open("wb") as dst:
            while chunk:=await file.read(1024*1024):
                total+=len(chunk)
                if total>max_bytes:raise HTTPException(413,"Upload too large")
                dst.write(chunk)
    source_type="setup-upload" if purpose=="setup" else "upload"
    m=scan_dataset(_normalize_scan_root(root),source_type=source_type,name=name)
    state.add_log("info",f"Uploaded {purpose} dataset {m.name}")
    return m

router.include_router(folder_upload_router)

@router.post("/datasets/upload-zip",response_model=DatasetManifest)
async def upload_zip(file:UploadFile=File(...),name:str=Form("uploaded-zip")):
    if not (file.filename or "").lower().endswith(".zip"):raise HTTPException(400,"Expected .zip")
    token=uuid.uuid4().hex[:12]; zpath=settings.storage_path/"uploads"/f"{token}.zip"; root=settings.storage_path/"uploads"/token; root.mkdir(parents=True,exist_ok=True)
    with zpath.open("wb") as out:shutil.copyfileobj(file.file,out)
    with zipfile.ZipFile(zpath) as zf:
        for member in zf.infolist():
            dest=(root/member.filename).resolve()
            if root.resolve() not in dest.parents and dest!=root.resolve():raise HTTPException(400,"Unsafe ZIP")
        zf.extractall(root)
    return scan_dataset(_normalize_scan_root(root),source_type="zip-upload",name=name)

@router.get("/datasets/{dataset_id}",response_model=DatasetManifest)
def get_dataset(dataset_id:str):return _manifest(dataset_id)

@router.get("/datasets/{dataset_id}/samples")
def samples(dataset_id:str,offset:int=0,limit:int=500,category:str|None=None):
    m=_manifest(dataset_id); rows=m.samples
    if category:rows=[x for x in rows if x.category==category]
    return {"total":len(rows),"items":[x.model_dump(mode="json") for x in rows[offset:offset+limit]]}

@router.get("/datasets/{dataset_id}/image/{sample_id}/{channel}")
def original_image(dataset_id:str,sample_id:str,channel:str):
    s=_sample(_manifest(dataset_id),sample_id)
    if channel not in s.images:raise HTTPException(404,"Channel not found")
    rec=s.images[channel]; suffix=Path(rec.absolute_path).suffix.lower(); media_type="image/tiff" if suffix in {".tif",".tiff"} else "image/bmp"; return FileResponse(rec.absolute_path,media_type=media_type,filename=rec.filename)

@router.get("/datasets/{dataset_id}/preview/{sample_id}/{channel}.png")
def preview(
    dataset_id:str, sample_id:str, channel:str,
    width:int=Query(default=0,ge=0,le=1024,description="Maximum thumbnail side in pixels; 0 keeps original resolution"),
    format:Literal["png","webp"]=Query(default="png",description="PNG full preview or lightweight WebP thumbnail"),
):
    try:
        target=get_image_preview(dataset_id,sample_id,channel,width=width,image_format=format)
    except FileNotFoundError as exc:
        raise HTTPException(404,str(exc)) from exc
    except UnidentifiedImageError as exc:
        raise HTTPException(415,"The source image cannot be decoded") from exc
    return FileResponse(target,media_type=f"image/{format}",headers={"Cache-Control":"private, max-age=0, must-revalidate"})

@router.post("/inspect/frame")
async def inspect_frame(
    bright_field:UploadFile=File(...),
    dark_field:UploadFile=File(...),
    spot:UploadFile=File(...),
    phase_contrast:UploadFile=File(...),
):
    """Inspect one synchronized four-camera frame set.

    This is the camera integration boundary: one request equals one lens and
    one HALCON execution. Folder jobs call the same bridge sequentially for
    each logical lens rather than passing a directory to HALCON.
    """
    uploads={"h":bright_field,"d":dark_field,"n":spot,"p":phase_contrast}
    with tempfile.TemporaryDirectory(prefix="lens-frame-",dir=settings.storage_path) as temporary:
        paths={}
        for channel,upload in uploads.items():
            suffix=Path(upload.filename or "frame.tif").suffix.lower()
            if suffix not in {".tif",".tiff",".bmp"}:raise HTTPException(415,f"Unsupported {channel} image format")
            target=Path(temporary)/f"{channel}{suffix}"
            with target.open("wb") as output:
                # Keep large TIFF copies off the event loop, and wait for an
                # in-flight copy before cancellation can remove its temp file.
                await run_frame_step(shutil.copyfileobj,upload.file,output)
            paths[channel]=str(target)
        async with frame_transaction():
            try:
                result=await run_frame_step(inspect_frame_paths,paths)
            except ValueError as error:
                raise HTTPException(422,str(error)) from error
            response={"frame_id":uuid.uuid4().hex[:16],"processed_at":datetime.now(timezone.utc),**result}
    return response

@router.post("/inspect/{dataset_id}/sample/{sample_id}",response_model=SampleInspection)
async def inspect_one(dataset_id:str,sample_id:str,req:RunInspectionRequest|None=None):
    try:validate_requested_script(req.script if req else None,req.lens_type if req else None)
    except ValueError as error:raise HTTPException(422,str(error)) from error
    m=_manifest(dataset_id); s=_sample(m,sample_id)
    async with frame_transaction():
        try:
            rows=await run_frame_step(inspect_sample,s,req.channels if req else None)
        except ValueError as error:
            raise HTTPException(422,str(error)) from error
        statuses={r.status for r in rows}; status="NOK" if "NOK" in statuses else "WARN" if "WARN" in statuses else "OK"
        result=SampleInspection(dataset_id=m.id,sample_id=s.id,position=s.position,wt_index=s.wt_index,category=s.category,status=status,expected_label=s.metadata.defect_label,channels=rows,defects=[d for r in rows for d in r.defects],created_at=datetime.now(timezone.utc))
        await run_frame_step(storage_service.maybe_store,m,s,result)
        publish_single_inspection(m,result)
    return result

@router.post("/inspect/{dataset_id}/run",response_model=JobState)
async def inspect_run(dataset_id:str,req:RunInspectionRequest):
    try:validate_requested_script(req.script,req.lens_type)
    except ValueError as error:raise HTTPException(422,str(error)) from error
    # Multiple tabs may press Run together. One dataset must have only one
    # writer; returning its active job preserves the existing response shape.
    for active in reversed(JOBS.values()):
        if active.dataset_id==dataset_id and active.status in {"queued","running"}:return active
    # Cancellation stops after the current HALCON frame. Do not let a fresh
    # run truncate its output file while the cancelled task can still write.
    for job_id,task in TASKS.items():
        previous=JOBS.get(job_id)
        if previous is not None and previous.dataset_id==dataset_id and not task.done():
            raise HTTPException(409,"Please wait for the current inspection frame to finish before starting this dataset again")
    m=_manifest(dataset_id); total=min(len(m.samples),req.max_samples) if req.max_samples else len(m.samples); job=new_job(dataset_id,total); start_job(job.id,req.channels,req.max_samples,req.delay_ms if req.delay_ms is not None else settings.default_job_delay_ms); return job

@router.get("/bv/scripts")
def bv_scripts():return {"scripts":available_scripts(getattr(BRIDGE,"version","unknown"))}

@router.post("/jobs/{job_id}/cancel",response_model=JobState)
async def cancel(job_id:str):
    if job_id not in JOBS:raise HTTPException(404,"Unknown job")
    return cancel_job(job_id)

@router.get("/jobs/{job_id}",response_model=JobState)
def job(job_id:str):
    if job_id not in JOBS:raise HTTPException(404,"Unknown job")
    return JOBS[job_id]

@router.get("/inspection/live")
async def inspection_live(response:Response,after_sequence:int|None=Query(default=None,ge=0),stream_id:str|None=None):
    """Discover the same current inspection from every tab/user/computer."""
    response.headers["Cache-Control"]="no-store"
    return live_snapshot(after_sequence=after_sequence,stream_id=stream_id)

@router.get("/results/{dataset_id}")
def results(dataset_id:str,limit:int=1000):return {"items":get_results(dataset_id,limit)}

@router.post("/actions/snapshot")
def snapshot(req:SnapshotRequest):
    s=_sample(_manifest(req.dataset_id),req.sample_id)
    if req.channel not in s.images:raise HTTPException(404,"Channel not found")
    src=Path(s.images[req.channel].absolute_path); folder=settings.storage_path/"snapshots"/datetime.now().strftime("%Y-%m-%d"); folder.mkdir(parents=True,exist_ok=True); target=folder/src.name; shutil.copy2(src,target); state.add_log("info",f"Snapshot saved: {target}"); return {"saved":str(target)}

@router.post("/history/archive-ring-buffer")
def archive_ring_buffer(req:RingBufferArchiveRequest):
    m=_manifest(req.dataset_id);rows=[s for s in m.samples if s.wt_index==req.wt_index]
    root=settings.storage_path/"Ringbuffer_Archives"/datetime.now().strftime("%Y%m%d_%H%M%S");root.mkdir(parents=True,exist_ok=True);count=0
    for s in rows:
        for rec in s.images.values():dst=root/rec.relative_path;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(rec.absolute_path,dst);count+=1
    state.add_log("info",f"Archived WT {req.wt_index} ring buffer ({count} images)");return {"archive":str(root),"images":count}

@router.delete("/history")
@router.post("/history/clear")
async def clear_history():
    """Clear uploaded datasets and their inspection results, preserving users and settings."""
    _require("Administrator")
    active_jobs=[job.id for job in JOBS.values() if job.status in {"queued","running"}]
    if active_jobs:
        raise HTTPException(409,"Cannot clear history while an inspection job is running")
    if any(not task.done() for task in TASKS.values()):
        raise HTTPException(409,"Please wait for the current inspection frame to finish before clearing history")
    folders=("catalogs","results","uploads","previews")
    removed={}
    for folder in folders:
        target=settings.storage_path/folder
        if target.exists():
            removed[folder]=sum(1 for path in target.rglob("*") if path.is_file())
            shutil.rmtree(target)
        else:
            removed[folder]=0
        target.mkdir(parents=True,exist_ok=True)
    state.add_log("warning",f"Inspection history cleared by {state.SESSION.username}: {removed}")
    history_cleared()
    return {"ok":True,"removed":removed}

@router.get("/actions/archive/{dataset_id}")
def archive(dataset_id:str):
    m=_manifest(dataset_id); folder=settings.storage_path/"archives"; folder.mkdir(parents=True,exist_ok=True); target=folder/f"{m.name.replace(' ','_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    with zipfile.ZipFile(target,"w",zipfile.ZIP_DEFLATED) as z:
        for s in m.samples:
            for rec in s.images.values():z.write(rec.absolute_path,arcname=rec.relative_path)
        rp=settings.storage_path/"results"/f"{dataset_id}.jsonl"
        if rp.exists():z.write(rp,arcname="results.jsonl")
    return FileResponse(target,media_type="application/zip",filename=target.name)

@router.get("/setup/focus-config")
def get_focus_config():return focus_configuration_payload(state.FOCUS_CONFIG)

@router.put("/setup/focus-config",response_model=FocusConfig)
def save_focus_config(req:FocusConfig):
    _require_setup();_require("Service")
    try:validate_focus_config(req)
    except ValueError as error:raise HTTPException(422,str(error)) from error
    state.FOCUS_CONFIG=req;state.save_model("focus_config.json",req)
    state.add_log("info",f"Focus evaluation limits updated by {state.SESSION.username}")
    return req

@router.post("/setup/focus-check")
def focus_check(req:FocusCheckRequest):
    s=_sample(_manifest(req.dataset_id),req.sample_id)
    if req.channel not in s.images:raise HTTPException(404,"Channel not found")
    try:payload=evaluate_focus(s.images[req.channel].absolute_path,req.channel,req.tab,state.FOCUS_CONFIG,state.SESSION.role)
    except ValueError as error:raise HTTPException(422,str(error)) from error
    return {**payload,"channel_name":_channel_name(req.channel)}

@router.post("/setup/focus/save-values")
def save_focus_values(req:FocusCheckRequest,camera_head:int=Query(default=1,ge=1,le=64)):
    sample=_sample(_manifest(req.dataset_id),req.sample_id)
    if req.channel not in sample.images:raise HTTPException(404,"Channel not found")
    try:payload=evaluate_focus(sample.images[req.channel].absolute_path,req.channel,req.tab,state.FOCUS_CONFIG,include_hidden=True)
    except ValueError as error:raise HTTPException(422,str(error)) from error
    folder=settings.storage_path/"focus_values";folder.mkdir(parents=True,exist_ok=True);name=f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S_%f')}_Head{camera_head}_Inbox.txt";p=folder/name
    lines=[payload["note"],*[f"{x['label']}={x['value'] if x['value'] is not None else 'n/a'} status={x['status']} optimum={x['optimum']} acceptable={x['acceptable']}" for x in payload["metrics"]]]
    p.write_text("\n".join(lines),encoding="utf-8");return FileResponse(p,media_type="text/plain",filename=name)

@router.post("/setup/data-package")
def data_package(req:DataPackageRequest,report:Literal["zip","pdf"]=Query(default="zip")):
    m=_manifest(req.dataset_id);s=_sample(m,req.sample_id) if req.sample_id else (m.samples[0] if m.samples else None)
    try:p=make_data_package(m,s,req.camera_head,report_only=report=="pdf")
    except ValueError as error:raise HTTPException(422,str(error)) from error
    return FileResponse(p,media_type="application/pdf" if report=="pdf" else "application/zip",filename=p.name)

@router.post("/registration/run",response_model=RegistrationResult)
def registration_run(req:RegistrationRunRequest):_require_setup();_require("Operator");m=_manifest(req.dataset_id);s=_sample(m,req.sample_id);return registration_service.run_registration(m,s,req.camera_head)

@router.get("/registration/current")
def registration_current(camera_head:int|None=Query(default=None,ge=1,le=64)):return registration_service.current(camera_head)

@router.post("/registration/save-outbox")
def registration_outbox(camera_head:int|None=Query(default=None,ge=1,le=64)):
    _require_setup(); _require("Operator")
    try:
        return {"saved":str(registration_service.save_outbox(camera_head))}
    except FileNotFoundError as exc:
        raise HTTPException(409,str(exc))

@router.post("/registration/direct-inbox")
def registration_inbox(camera_head:int|None=Query(default=None,ge=1,le=64),confirmed:bool=Query(default=False)):
    _require_setup(); _require("Service")
    if not confirmed:raise HTTPException(409,"Confirm direct Inbox replacement before continuing. The previous registration will be archived.")
    try:
        return {"saved":str(registration_service.direct_inbox(camera_head)),"calibration_status":"offline-estimate","applied_to_inference":False}
    except FileNotFoundError as exc:
        raise HTTPException(409,str(exc))

@router.websocket("/ws/jobs/{job_id}")
async def job_socket(ws:WebSocket,job_id:str):
    await ws.accept()
    if job_id not in JOBS:await ws.send_json({"type":"failed","error":"Unknown job"}); await ws.close(code=1008); return
    q:asyncio.Queue=asyncio.Queue(maxsize=200); SUBSCRIBERS[job_id].add(q)
    try:
        await ws.send_json({"type":"snapshot","job":JOBS[job_id].model_dump(mode="json")})
        if JOBS[job_id].status in {"completed","failed","cancelled"}:return
        while True:
            payload=await q.get(); await ws.send_json(payload)
            if payload.get("type") in {"completed","failed","cancelled"}:break
    except WebSocketDisconnect:pass
    finally:SUBSCRIBERS[job_id].discard(q)

@router.websocket("/ws/inspection")
async def inspection_socket(ws:WebSocket):
    """Read-only system stream; viewers never start, cancel, or own jobs."""
    await ws.accept()
    queue:asyncio.Queue=asyncio.Queue(maxsize=200)
    LIVE_SUBSCRIBERS.add(queue)
    # Register before taking the snapshot. Events queued while send_json
    # yields are delivered afterwards, and duplicate older events are skipped.
    initial=live_snapshot(); last_sequence=initial["sequence"]
    receive_task=asyncio.create_task(ws.receive())
    event_task=asyncio.create_task(queue.get())
    try:
        await ws.send_json(initial)
        while True:
            done,_=await asyncio.wait({receive_task,event_task},timeout=20,return_when=asyncio.FIRST_COMPLETED)
            if receive_task in done:
                message=receive_task.result()
                if message["type"]=="websocket.disconnect":break
                # Reading disconnects even while idle avoids leaking viewer
                # queues until the next lens is inspected.
                receive_task=asyncio.create_task(ws.receive())
            if event_task in done:
                payload=event_task.result()
                if payload.get("type")=="resync":payload=live_snapshot()
                if payload["sequence"]>last_sequence:
                    await ws.send_json(payload); last_sequence=payload["sequence"]
                event_task=asyncio.create_task(queue.get())
            elif not done:
                await ws.send_json({"type":"heartbeat","stream_id":initial["stream_id"],"sequence":last_sequence})
    except (WebSocketDisconnect,RuntimeError,asyncio.CancelledError):pass
    finally:
        LIVE_SUBSCRIBERS.discard(queue)
        receive_task.cancel(); event_task.cancel()
        try:await asyncio.gather(receive_task,event_task,return_exceptions=True)
        except asyncio.CancelledError:pass

'use client';

import {useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Clipboard,FolderOpen,FolderUp,Loader2,X} from 'lucide-react';
import {api} from '@/lib/api';
import {datasetFolderPath,readDatasetZip} from '@/lib/dataset-source';
import {BackendFolderPicker} from './FilterPickerDialog';
import './dataset-loader.css';

export function DatasetLoader({open,onClose,onLoaded}:{open:boolean;onClose:()=>void;onLoaded:(id:string)=>void}){
  const [path,setPath]=useState('');
  const [name,setName]=useState('Inspection lot');
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [progress,setProgress]=useState<number|null>(null);
  const [source,setSource]=useState<'server'|'upload'>('server');
  const [folders,setFolders]=useState<Awaited<ReturnType<typeof api.localFolders>>|null>(null);
  const [browsing,setBrowsing]=useState(false);
  const [folderBusy,setFolderBusy]=useState(false);
  const [folderError,setFolderError]=useState('');
  const pathRef=useRef<HTMLInputElement>(null);
  const uploadRef=useRef<HTMLInputElement>(null);

  useEffect(()=>{
    if (!open) return;
    pathRef.current?.focus();
    function selected(event:Event) {
      const {path:folder,error:problem}=(event as CustomEvent<{path?:string;error?:string}>).detail;
      setFolderBusy(false);
      if (folder) setPath(folder);
      if (problem) setError(problem);
    }
    window.addEventListener('bv4cam-dataset-folder', selected);
    return ()=>window.removeEventListener('bv4cam-dataset-folder', selected);
  },[open]);

  useEffect(()=>{
    if (!open) return;
    const close=(event:KeyboardEvent)=>{if(event.key==='Escape'&&!busy&&!browsing&&!folderBusy)onClose()};
    window.addEventListener('keydown',close);
    return ()=>window.removeEventListener('keydown',close);
  },[open,busy,browsing,folderBusy,onClose]);

  if(!open||typeof document==='undefined')return null;

  async function browseServer(folder?:string){
    setBrowsing(true);
    setFolderBusy(true);
    setFolderError('');
    try { setFolders(await api.localFolders(folder)); }
    catch(cause) { setFolderError(cause instanceof Error ? cause.message : 'Cannot read backend folders.'); }
    finally { setFolderBusy(false); }
  }

  function browse(){
    setError('');
    if(window.__BV4CAM_DESKTOP_TOOLS__===true){
      setFolderBusy(true);
      window.location.href='bv4cam-desktop://dataset-folder/';
      return;
    }
    // Start at the backend roots so the operator can choose a different drive.
    void browseServer();
  }

  async function paste(){
    try{
      setPath(await navigator.clipboard.readText());
      setError('');
    }catch{
      setError('Paste into the folder field with Ctrl+V.');
    }
    pathRef.current?.focus();
  }

  async function importDataset(load:()=>Promise<{id:string;sample_count:number}>){
    setBusy(true);
    setError('');
    try{
      const dataset=await load();
      if(!dataset.sample_count)throw new Error('No supported inspection images were found.');
      onLoaded(dataset.id);
      onClose();
    }catch(cause){
      setError(cause instanceof Error ? cause.message : 'Unable to load the dataset.');
    }finally{
      setBusy(false);
      setProgress(null);
      if(uploadRef.current)uploadRef.current.value='';
    }
  }

  async function loadPath(){
    const value=path.trim();
    setProgress(null);
    await importDataset(async()=>{
      if(/^https?:\/\//i.test(value)){
        return api.uploadZip(await readDatasetZip(value),name.trim()||undefined);
      }
      return api.loadPath(datasetFolderPath(value),name.trim()||undefined);
    });
  }

  function upload(files:FileList|null){
    if(!files?.length)return;
    setProgress(0);
    void importDataset(()=>api.uploadFolder(
      files,name.trim()||'Inspection lot',(count,total)=>setProgress(Math.round(count/Math.max(1,total)*100)),
    ));
  }

  const directoryAttributes={webkitdirectory:''};
  return createPortal(<div className="modalBack uploadModalBack" onPointerDown={event=>{if(event.target===event.currentTarget&&!busy&&!folderBusy)onClose()}}>
    <section className="datasetImportDialog" role="dialog" aria-modal="true" aria-labelledby="dataset-import-title">
      <header>
        <span><FolderOpen aria-hidden="true"/></span>
        <h2 id="dataset-import-title">Load dataset</h2>
        <button type="button" onClick={onClose} disabled={busy||folderBusy} aria-label="Close dataset loader"><X/></button>
      </header>
      <form onSubmit={event=>{event.preventDefault();if(!busy&&!folderBusy&&source==='server'&&path.trim())void loadPath()}}>
        <nav aria-label="Dataset source">
          <button type="button" disabled={busy||folderBusy} aria-pressed={source==='server'} onClick={()=>setSource('server')}>Folder path or link</button>
          <button type="button" disabled={busy||folderBusy} aria-pressed={source==='upload'} onClick={()=>setSource('upload')}>Upload folder</button>
        </nav>
        <label>Dataset name<input value={name} disabled={busy} onChange={event=>setName(event.target.value)} placeholder="Inspection lot"/></label>
        {source==='server'?<>
          <label htmlFor="dataset-folder-path">Folder path or ZIP link</label>
          <div className="datasetImportPath">
            <input ref={pathRef} id="dataset-folder-path" value={path} disabled={busy} onChange={event=>setPath(event.target.value)}
              placeholder={'D:\\Inspection Data\\Lot 01'} autoComplete="off" spellCheck={false}/>
            <button type="button" disabled={busy||folderBusy} onClick={()=>void paste()} aria-label="Paste folder path"><Clipboard/>Paste</button>
            <button type="button" disabled={busy||folderBusy} onClick={browse}><FolderOpen/>{folderBusy?'Opening…':'Browse'}</button>
          </div>
          <small>Choose a folder on the inspection PC, paste its path or file URL, or use a direct ZIP link.</small>
        </>:<>
          <input ref={uploadRef} type="file" {...directoryAttributes} hidden multiple onChange={event=>upload(event.target.files)}/>
          <small>Use this option when the images are on a different computer.</small>
        </>}
        {error&&<p role="alert">{error}</p>}
        <footer>
          {busy&&<span role="status"><Loader2 className="spin"/>{progress===null?'Loading dataset…':progress===100?'Checking image names…':`${progress}% uploaded`}</span>}
          <button type="button" onClick={onClose} disabled={busy||folderBusy}>Cancel</button>
          {source==='server'?<button type="submit" className="datasetImportPrimary" disabled={busy||folderBusy||!path.trim()}>Load dataset</button>
            :<button type="button" className="datasetImportPrimary" disabled={busy} onClick={()=>uploadRef.current?.click()}><FolderUp/>Choose folder</button>}
        </footer>
      </form>
    </section>
    {browsing&&<BackendFolderPicker title="Choose an image folder" folders={folders} busy={folderBusy} error={folderError} onNavigate={folder=>void browseServer(folder)}
      onSelect={folder=>{setPath(folder);setBrowsing(false)}} onClose={()=>setBrowsing(false)}/>}
  </div>,document.body);
}

'use client';

import {useEffect,useMemo,useState} from 'react';
import {Activity,ChartNoAxesCombined,BookOpen,ChevronDown,CircleUserRound,Database,FolderUp,LogIn,Palette,RefreshCw,Settings2,ShieldCheck,Square} from 'lucide-react';
import {api} from '@/lib/api';
import type {SystemInfo} from '@/types';
import {openManual} from '@/lib/open-manual';
import {useUI} from './UIProvider';
import {ViewerThemeButton} from './ViewerThemeButton';
import {DesktopMinimize} from './DesktopMinimize';

type DashboardStats={yieldPct:number;total:number;nokRate:number;evaluated:number};
type Props={info:SystemInfo|null;onRefresh:()=>void;stats?:DashboardStats;workstation?:boolean;onUpload?:()=>void;onTrendLine?:()=>void;onLayout?:()=>void;operationMode?:'AUTO'|'MANUAL';modeControl?:{action:string;detail:string;busy:boolean;stopping?:boolean;onClick:()=>void;onSetup?:()=>void;onRuns?:()=>void}};

export function TopBar({info,onRefresh,stats,workstation=false,onUpload,onTrendLine,onLayout,operationMode,modeControl}:Props){
  const{canCustomize,loggedIn}=useUI();
  const[now,setNow]=useState(new Date());
  const[busy,setBusy]=useState(false);
  const[open,setOpen]=useState(false);
  const[notice,setNotice]=useState('');
  const[user,setUser]=useState(info?.session.username||'service.dev');
  const[password,setPassword]=useState('');
  useEffect(()=>{const t=setInterval(()=>setNow(new Date()),1000);return()=>clearInterval(t)},[]);
  useEffect(()=>{if(info)setUser(info.session.username)},[info]);
  const automatic=operationMode ? operationMode==='AUTO' : info?.mode!=='SETUP';
  const mode=automatic?'AUTO':'SETUP';
  const modeClass=mode.toLowerCase();
  const modeDetail=modeControl?.detail||(automatic?'Automatic operation':'Setup operation');
  const yieldPct=Math.max(0,Math.min(100,stats?.yieldPct||0));
  const halconOnline=useMemo(()=>!!info?.bridge&&!/offline|unavailable|none|disconnected/i.test(info.bridge),[info?.bridge]);

  async function login(){setBusy(true);setNotice('');try{await api.login(user,password);setPassword('');setOpen(false);window.dispatchEvent(new Event('lens-auth-changed'));onRefresh()}catch(e){setNotice((e as Error).message)}finally{setBusy(false)}}

  if(workstation){
    return <header className="oakMachineHeader referenceMachineHeader">
      <div className="referenceTitle emageHeaderTitle"><img src="/brand/emage-mark.png" alt="Emage Group"/><span><b>DSM BV 4Cam Inspection System</b><small>Emage Group · Optical Quality Inspection</small></span><div className="referenceTitleActions">{onTrendLine&&<button disabled={!loggedIn} onClick={onTrendLine} title="Open Trend Line" aria-label="Open Trend Line"><ChartNoAxesCombined/></button>}<button disabled={!loggedIn} onClick={onUpload} title="Upload image folder"><FolderUp/></button>{canCustomize?<button onClick={onLayout} title="Adjust dashboard layout"><Settings2/></button>:<ViewerThemeButton/>}<button disabled={!loggedIn} onClick={()=>void openManual().catch(error=>setNotice(error.message))} title="Open English manual" aria-label="Open English manual"><BookOpen/></button><DesktopMinimize/></div></div>
      <div className="referenceContextCard"><small>Line</small><b>{info?.settings.line_name||'—'}</b></div>
      <div className="referenceContextCard"><small>Station {info?.settings.station_index??'—'}</small><b>{info?.settings.station_name||'—'}</b></div>
      {modeControl ? <div className="dashboardModeControls">
        <button className={`oakMode referenceMode ${modeClass}`} onClick={modeControl.onClick} disabled={busy||modeControl.busy||!loggedIn} aria-label={modeControl.action} title={modeControl.action}>
          {modeControl.stopping?<Square/>:<Activity/>}<span><b>{modeControl.action}</b><small>{modeDetail}</small></span>
        </button>
        {modeControl.onSetup&&<button className="dashboardSetupButton" onClick={modeControl.onSetup} disabled={busy||modeControl.busy||!loggedIn}>Setup</button>}
        {modeControl.onRuns&&<button className="dashboardSetupButton" onClick={modeControl.onRuns} disabled={!loggedIn}>Runs</button>}
      </div> : <div className={`oakMode referenceMode ${modeClass} modeReadout`}><Activity/><span><b>{mode}</b><small>{modeDetail}</small></span></div>}
      <div className="referenceConnection" title={info?'Backend connected; camera and PLC connections are not reported by this API.':'Backend unavailable'}><i/><span><b>{info?'Backend connected':'Disconnected'}</b><small><Database/> HALCON {halconOnline?'available':'unavailable'}</small></span></div>
{stats && (
  <div className="referenceYield">
    <i
      style={{
        '--yield': `${yieldPct * 3.6}deg`,
      } as React.CSSProperties}
    />

    <div className="flex flex-col justify-center">
      <small>
        Yield (Current WT)
      </small>

      <div
        className="flex flex-row items-center gap-2 whitespace-nowrap"
        style={{ marginTop: '8px' }}
      >
        <b
          className="whitespace-nowrap"
          style={{ marginTop: 0 }}
        >
          {yieldPct.toFixed(1)}%
        </b>

        <em
          className="whitespace-nowrap not-italic"
          style={{ marginTop: 0 }}
        >
          -  ({stats.evaluated.toLocaleString()} / {stats.total.toLocaleString()})
        </em>
      </div>
    </div>
  </div>
)}
{stats && (
  <div className="referenceTotal">
    <small>Total Lenses Today</small>

    <div
      className="flex flex-row items-center gap-2 whitespace-nowrap"
      style={{ marginTop: '8px' }}
    >
      <b
        className="whitespace-nowrap"
        style={{ marginTop: 0 }}
      >
        {stats.total.toLocaleString()}
      </b>

      <em
        className="whitespace-nowrap not-italic"
        style={{ marginTop: 0 }}
      >
       <span>   -   ( NOK: {stats.nokRate.toFixed(1)}% ) </span>
      </em>
    </div>
  </div>
)}
      <div className="referenceClock"><small>{now.toLocaleDateString(undefined,{weekday:'short',month:'short',day:'numeric',year:'numeric'})}</small><b>{now.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'})}</b></div>
      <div className="userMenu oakUserMenu">
        <button className="oakUser referenceUser" onClick={()=>setOpen(v=>!v)} title="User & workstation"><CircleUserRound/><span><b>{info?.session.username||'Operator'}</b><small>{info?.session.role||'Production'}</small></span><ChevronDown/></button>
        {open&&<div className="userPopover premiumUserPopover oakUserPopover">
          <div className="popoverTitle"><ShieldCheck/> User & workstation</div>
          <p className="popoverHint">Development identity. Production should obtain role/permissions from the authenticated backend.</p>
          <label>User<input value={user} onChange={e=>setUser(e.target.value)}/></label>
          <label>Password<input type="password" value={password} onChange={e=>setPassword(e.target.value)}/></label>
          <button onClick={login}><LogIn/> Apply user</button>
          <div className="userUtilityRow">{canCustomize?<button onClick={()=>{setOpen(false);window.dispatchEvent(new Event('lens-open-customizer'))}}><Palette/>Interface Studio</button>:<ViewerThemeButton/>}<button onClick={()=>{setOpen(false);onRefresh()}}><RefreshCw/>Refresh</button></div>
        </div>}
      </div>
      {notice&&<button className="oakHeaderNotice" onClick={()=>setNotice('')}>{notice}</button>}
    </header>
  }

  return <header className="topBar productionTopBar premiumTopBar">
    <div className="titleGroup productionTitle premiumTitleGroup"><div className="titleIcon emageHeaderMark"><img src="/brand/emage-mark.png" alt="Emage Group"/></div><div className="premiumTitleText"><div className="premiumTitleLine"><h1>DSM BV 4Cam Inspection System</h1><span>Dashboard</span></div><p>Emage Group · Optical Quality Inspection</p></div></div>
    <div className="premiumHeaderCenter"><div className="premiumMachineContext"><span><small>LINE</small><b>{info?.settings.line_name||'—'}</b></span><i/><span><small>STATION</small><b>{info?.settings.station_name||'—'}</b></span></div><div className={`modePill productionMode premiumMode ${modeClass} modeReadout`}><i/><span><b>{mode}</b><small>{modeDetail}</small></span></div><div className="connectionPill productionConnection premiumConnection" title="Backend / bridge status"><i/><span><b>{info?'Connected':'Unknown'}</b><small><Database/> API / HALCON</small></span></div></div>
    <div className="topStatus productionStatus premiumHeaderRight">{stats&&<><div className="premiumHeaderMetric yield"><small>YIELD</small><b>{yieldPct.toFixed(1)}%</b><em>{stats.evaluated} evaluated</em></div><div className="premiumHeaderMetric total"><small>LENSES</small><b>{stats.total.toLocaleString()}</b><em className={stats.nokRate>5?'dangerText':''}>{stats.nokRate.toFixed(1)}% NOK</em></div></>}<div className="premiumHeaderMetric clock"><small>{now.toLocaleDateString(undefined,{month:'short',day:'2-digit'})}</small><b>{now.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})}</b><em>{now.toLocaleDateString(undefined,{weekday:'short'})}</em></div><div className="userMenu"><button className="userButton productionUser premiumUser" onClick={()=>setOpen(v=>!v)}><CircleUserRound/><span><b>{info?.session.username||'Operator'}</b><small>{info?.session.role||'Production'}</small></span><ChevronDown/></button>{open&&<div className="userPopover premiumUserPopover"><div className="popoverTitle"><ShieldCheck/> User & workstation</div><p className="popoverHint">Authenticated workstation access.</p><label>User<input value={user} onChange={e=>setUser(e.target.value)}/></label><label>Password<input type="password" value={password} onChange={e=>setPassword(e.target.value)}/></label><button onClick={login}><LogIn/> Sign in</button><div className="userUtilityRow">{canCustomize?<button onClick={()=>{setOpen(false);window.dispatchEvent(new Event('lens-open-customizer'))}}><Palette/>Customize UI</button>:<ViewerThemeButton/>}<button onClick={()=>{setOpen(false);onRefresh()}}><RefreshCw/>Refresh</button></div></div>}</div></div>
    {notice&&<button className="oakHeaderNotice legacy" onClick={()=>setNotice('')}>{notice}</button>}
  </header>
}

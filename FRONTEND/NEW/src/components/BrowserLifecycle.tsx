'use client';
import {useEffect} from 'react';
import {sharedInspectionSocketUrl} from '@/lib/api';

/** One connection per tab, including login screens and background tabs. */
export function BrowserLifecycle(){
  useEffect(()=>{
    if(!window.__LENS_RUNTIME_CONFIG__?.browserLifecycle)return;
    const inspection=sharedInspectionSocketUrl();
    if(!inspection)return;
    const url=inspection.replace(/\/ws\/inspection$/,'/ws/browser-lifecycle');
    let socket:WebSocket|undefined;
    let retry:ReturnType<typeof setTimeout>|undefined;
    let suspended=false;
    const connect=()=>{
      if(suspended)return;
      socket=new WebSocket(url);
      socket.onclose=()=>{if(!suspended)retry=setTimeout(connect,1000)};
    };
    const pause=()=>{
      suspended=true;
      clearTimeout(retry);
      socket?.close();
    };
    const resume=()=>{if(suspended){suspended=false;connect()}};
    window.addEventListener('pagehide',pause);
    window.addEventListener('pageshow',resume);
    connect();
    return ()=>{
      pause();
      window.removeEventListener('pagehide',pause);
      window.removeEventListener('pageshow',resume);
    };
  },[]);
  return null;
}

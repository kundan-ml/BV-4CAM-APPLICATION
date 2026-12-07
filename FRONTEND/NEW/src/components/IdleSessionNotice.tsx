'use client';

import {useEffect,useState} from 'react';
import {request} from '@/lib/api';

type IdleStatus={logged_in:boolean;remaining_seconds:number|null};

export function IdleSessionNotice({loggedIn}:{loggedIn:boolean}){
  const [remaining,setRemaining]=useState<number|null>(null);
  useEffect(()=>{
    if(!loggedIn){setRemaining(null);return}
    let active=true;
    let pending=false;
    let sequence=0;
    let deadline:number|null=null;
    let lastActivity=-Infinity;
    async function refresh(touch=false){
      if(!active||(!touch&&pending))return;
      const id=++sequence;
      pending=true;
      try{
        const result=await request<IdleStatus>('/auth/activity',touch?{method:'POST'}:{cache:'no-store'});
        if(!active||id!==sequence)return;
        if(result.logged_in===false){window.dispatchEvent(new Event('lens-auth-changed'));return}
        deadline=typeof result.remaining_seconds==='number'?performance.now()+result.remaining_seconds*1000:null;
        tick();
      }catch{
        // A transport error does not establish that the session expired.
      }finally{if(id===sequence)pending=false}
    }
    function tick(){setRemaining(deadline===null?null:Math.max(0,Math.ceil((deadline-performance.now())/1000)))}
    function activity(event:Event){
      const now=performance.now();
      if(!event.isTrusted||document.visibilityState!=='visible'||now-lastActivity<8000)return;
      lastActivity=now;
      void refresh(true);
    }
    const events=['pointerdown','keydown','input','wheel'];
    for(const type of events)window.addEventListener(type,activity,{capture:true,passive:true});
    const poll=window.setInterval(()=>void refresh(),5000);
    const countdown=window.setInterval(tick,1000);
    void refresh();
    return()=>{
      active=false;window.clearInterval(poll);window.clearInterval(countdown);
      for(const type of events)window.removeEventListener(type,activity,true);
    };
  },[loggedIn]);

  return loggedIn&&remaining!==null&&remaining<=20?<div className="idleSessionNotice" role="status">
    {remaining>0?`Your session expires in ${remaining}s. Interact with the app to stay signed in.`:'Checking session expiry?'}
  </div>:null;
}

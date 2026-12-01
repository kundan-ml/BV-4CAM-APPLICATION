'use client';

import {useEffect,useRef,useState} from 'react';

/** Serializes preview requests and pauses the loop for explicit camera writes. */
export function useCameraGrab(capture:()=>Promise<void>,onError:(error:Error)=>void){
  const [grabbing,setGrabbing]=useState(false);
  const [snapping,setSnapping]=useState(false);
  const [changing,setChanging]=useState(false);
  const captureRef=useRef(capture);
  const errorRef=useRef(onError);
  const loop=useRef<AbortController|null>(null);
  const flight=useRef<Promise<void>|null>(null);
  const paused=useRef(false);
  const mounted=useRef(true);
  captureRef.current=capture;
  errorRef.current=onError;
  useEffect(()=>{
    mounted.current=true;
    return()=>{mounted.current=false;loop.current?.abort()};
  },[]);

  async function snap(){
    if(flight.current||paused.current||!mounted.current)return true;
    setSnapping(true);
    const pending=Promise.resolve().then(()=>captureRef.current());
    flight.current=pending;
    try{await pending;return true}
    catch(error){
      if(mounted.current)errorRef.current(error as Error);
      return false;
    }finally{
      flight.current=null;
      if(mounted.current)setSnapping(false);
    }
  }

  async function start(){
    if(loop.current)return;
    const controller=new AbortController();
    loop.current=controller;
    setGrabbing(true);
    try{
      while(!controller.signal.aborted&&await snap()){
        if(!controller.signal.aborted)await new Promise(resolve=>window.setTimeout(resolve,180));
      }
    }finally{
      loop.current=null;
      if(mounted.current)setGrabbing(false);
    }
  }

  async function change(operation:()=>Promise<void>){
    if(paused.current)return;
    paused.current=true;
    setChanging(true);
    try{
      await flight.current?.catch(()=>{});
      if(mounted.current)await operation();
    }catch(error){
      if(mounted.current)errorRef.current(error as Error);
    }finally{
      paused.current=false;
      if(mounted.current)setChanging(false);
    }
  }

  return {grabbing,snapping,changing,snap,start,stop:()=>loop.current?.abort(),change};
}

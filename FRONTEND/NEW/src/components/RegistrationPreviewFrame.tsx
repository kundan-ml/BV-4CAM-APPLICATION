'use client';

import {useEffect,useRef,useState,type ReactNode,type PointerEvent} from 'react';

export interface RegistrationView {zoom:number; x:number; y:number}
export const FIT_VIEW:RegistrationView={zoom:1,x:.5,y:.5};

function clamp(value:number,min:number,max:number){return Math.min(max,Math.max(min,value))}

export function zoomRegistration(view:RegistrationView,factor:number,point={x:view.x,y:view.y}):RegistrationView{
  const zoom=clamp(view.zoom*factor,1,8);
  const ratio=view.zoom/zoom;
  return zoom===1?FIT_VIEW:{
    zoom,x:clamp(point.x+(view.x-point.x)*ratio,0,1),y:clamp(point.y+(view.y-point.y)*ratio,0,1),
  };
}

export function RegistrationPreviewFrame({src,label,view,onView,onError,children,onPick}:{
  src?:string;label:string;view:RegistrationView;onView:(view:RegistrationView)=>void;
  onError:()=>void;children:ReactNode;onPick?:()=>void;
}){
  const host=useRef<HTMLDivElement>(null);
  const [viewport,setViewport]=useState({width:0,height:0});
  const [photo,setPhoto]=useState({width:0,height:0});
  const gesture=useRef<{id:number;x:number;y:number;view:RegistrationView;w:number;h:number;moved:boolean}|null>(null);
  const suppressClick=useRef(false);
  const fit=photo.width&&photo.height?Math.min(viewport.width/photo.width,viewport.height/photo.height):0;
  const width=photo.width*fit*view.zoom;
  const height=photo.height*fit*view.zoom;
  const left=viewport.width/2-view.x*width;
  const top=viewport.height/2-view.y*height;
  const sourceGeometry=useRef({width,height,left,top,view,onView,src});
  sourceGeometry.current={width,height,left,top,view,onView,src};

  useEffect(()=>{
    const element=host.current;
    if(!element)return;
    const observer=new ResizeObserver(([entry])=>{
      setViewport({width:entry.contentRect.width,height:entry.contentRect.height});
    });
    observer.observe(element);
    const wheel=(event:WheelEvent)=>{
      const geometry=sourceGeometry.current;
      if(!geometry.src||!geometry.width||!geometry.height||!event.deltaY)return;
      event.preventDefault();
      const bounds=element.getBoundingClientRect();
      const x=clamp((event.clientX-bounds.left-geometry.left)/geometry.width,0,1);
      const y=clamp((event.clientY-bounds.top-geometry.top)/geometry.height,0,1);
      geometry.onView(zoomRegistration(geometry.view,event.deltaY<0?1.2:1/1.2,{x,y}));
    };
    element.addEventListener('wheel',wheel,{passive:false});
    return()=>{observer.disconnect();element.removeEventListener('wheel',wheel)};
  },[]);

  function down(event:PointerEvent<HTMLDivElement>){
    suppressClick.current=false;
    if(!src||view.zoom<=1||!width||!height||event.button!==0)return;
    gesture.current={id:event.pointerId,x:event.clientX,y:event.clientY,view,w:width,h:height,moved:false};
  }
  function move(event:PointerEvent<HTMLDivElement>){
    const start=gesture.current;
    if(!start||start.id!==event.pointerId)return;
    const dx=event.clientX-start.x,dy=event.clientY-start.y;
    if(!start.moved&&Math.hypot(dx,dy)<4)return;
    if(!start.moved)event.currentTarget.setPointerCapture(event.pointerId);
    start.moved=true;
    suppressClick.current=true;
    onView({zoom:start.view.zoom,x:clamp(start.view.x-dx/start.w,0,1),y:clamp(start.view.y-dy/start.h,0,1)});
  }

  return <div ref={host} className={`registrationPreviewFrame ${src&&view.zoom>1?'registrationPannable':''}`}
    onPointerDown={down} onPointerMove={move} onPointerUp={()=>{gesture.current=null}}
    onPointerLeave={()=>{if(!gesture.current?.moved)gesture.current=null}}
    onPointerCancel={()=>{gesture.current=null;suppressClick.current=false}}>
    {src?<img src={src} draggable={false} alt={label} className="registrationLinkedImage"
      style={fit?{width,height,left,top,right:'auto',bottom:'auto'}:undefined}
      onLoad={event=>{const {naturalWidth,naturalHeight}=event.currentTarget;setPhoto(current=>current.width===naturalWidth&&current.height===naturalHeight?current:{width:naturalWidth,height:naturalHeight})}}
      onError={onError}/>:children}
    {onPick&&<button className="registrationCanvasPicker" type="button" onClick={()=>{if(!suppressClick.current)onPick();suppressClick.current=false}}
      aria-label={`Load images from ${label} canvas`} title="Load an image set"><span>{src?'Load images':'Load 3–4 images'}</span></button>}
  </div>;
}

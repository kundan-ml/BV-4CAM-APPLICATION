'use client';
import {useEffect} from 'react';
import {useRouter} from 'next/navigation';
import {CustomizationDrawer} from '@/components/CustomizationDrawer';
import {useUI} from '@/components/UIProvider';

export default function UIStudioPage(){
  const{authReady,canCustomize}=useUI();
  const router=useRouter();
  useEffect(()=>{if(authReady&&!canCustomize)router.replace('/')},[authReady,canCustomize,router]);
  if(!authReady||!canCustomize)return null;
  return <main className="studioWindowPage"><CustomizationDrawer open popout onClose={()=>window.close()}/></main>;
}

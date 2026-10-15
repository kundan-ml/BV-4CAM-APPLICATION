'use client';
import {UIProvider} from './UIProvider';
import type {UiPreferences} from './UIProvider';
import {BrowserLifecycle} from './BrowserLifecycle';

export function ClientProviders({children,initialPreferences}:{children:React.ReactNode;initialPreferences?:Partial<UiPreferences>}){
  return <UIProvider initialPreferences={initialPreferences}><BrowserLifecycle/>{children}</UIProvider>;
}

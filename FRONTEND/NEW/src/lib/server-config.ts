import path from 'node:path';

/** Launcher values are read at request time, after a portable build is made. */
export function getBackendApiUrl():string{
  return (process.env.BACKEND_API_URL||process.env.NEXT_PUBLIC_API_URL||'http://localhost:8000/api/v1').replace(/\/+$/,'');
}

export function getUiConfigPath():string{
  return process.env.LENS_UI_CONFIG_FILE
    ?path.resolve(process.env.LENS_UI_CONFIG_FILE)
    :path.join(process.cwd(),'config','ui-preferences.json');
}

/** Expose only the socket endpoint; private launcher settings stay on the server. */
export function runtimeClientConfigScript():string{
  const config=process.env.LENS_BACKEND_WS_URL?{backendWsUrl:process.env.LENS_BACKEND_WS_URL,browserLifecycle:process.env.LENS_BROWSER_LIFECYCLE==='1'}:{};
  const json=JSON.stringify(config).replace(/</g,'\\u003c').replace(/\u2028/g,'\\u2028').replace(/\u2029/g,'\\u2029');
  return `window.__LENS_RUNTIME_CONFIG__=${json};`;
}

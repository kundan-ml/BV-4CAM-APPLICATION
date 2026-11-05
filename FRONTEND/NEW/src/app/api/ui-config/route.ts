import {randomUUID} from 'node:crypto';
import {mkdir,readFile,rename,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {NextResponse} from 'next/server';
import {getDefaultUiPreferences} from '@/lib/default-ui-config';
import {getBackendApiUrl,getUiConfigPath} from '@/lib/server-config';
import {canCustomizeInterface} from '@/lib/permissions';

export const runtime='nodejs';
export const dynamic='force-dynamic';

export async function GET(){
  try{
    const preferences=JSON.parse(await readFile(getUiConfigPath(),'utf8'));
    return NextResponse.json(preferences);
  }catch(error){
    if((error as NodeJS.ErrnoException).code==='ENOENT')return NextResponse.json(getDefaultUiPreferences());
    return NextResponse.json({error:'Unable to read UI configuration.'},{status:500});
  }
}

export async function PUT(request:Request){
  const origin=request.headers.get('origin');
  if(request.headers.get('sec-fetch-site')==='cross-site'||(origin!==null&&origin!==new URL(request.url).origin))return NextResponse.json({error:'Cross-origin UI changes are not allowed.'},{status:403});
  try{
    const backend=getBackendApiUrl();
    const sessionResponse=await fetch(`${backend}/auth/current`,{cache:'no-store',headers:{cookie:request.headers.get('cookie')||'',authorization:request.headers.get('authorization')||''}});
    const session=sessionResponse.ok?await sessionResponse.json():null;
    if(!canCustomizeInterface(session?.role,session?.logged_in===true))return NextResponse.json({error:'Superuser permission required to change the interface.'},{status:403});
    const preferences=await request.json();
    if(!preferences||typeof preferences!=='object'||Array.isArray(preferences)){
      return NextResponse.json({error:'UI configuration must be an object.'},{status:400});
    }
    const target=getUiConfigPath();
    const temporary=`${target}.${process.pid}.${randomUUID()}.tmp`;
    await mkdir(path.dirname(target),{recursive:true});
    await writeFile(temporary,`${JSON.stringify(preferences,null,2)}\n`,'utf8');
    await rename(temporary,target);
    return NextResponse.json({ok:true,preferences});
  }catch{
    return NextResponse.json({error:'Unable to save UI configuration.'},{status:500});
  }
}

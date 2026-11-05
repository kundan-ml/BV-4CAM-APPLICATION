import {NextResponse} from 'next/server';
import {getBackendApiUrl} from '@/lib/server-config';
import {canCustomizeInterface} from '@/lib/permissions';

export const dynamic='force-dynamic';

export async function GET(request:Request){
  try{
    const backend=getBackendApiUrl();
    const response=await fetch(`${backend}/auth/current`,{cache:'no-store',headers:{cookie:request.headers.get('cookie')||'',authorization:request.headers.get('authorization')||''}});
    if(!response.ok)return NextResponse.json({canCustomize:false,error:'Unable to verify superuser access.'},{status:503});
    const session=await response.json();
    const loggedIn=session.logged_in===true&&session.role!=='NoUser';
    return NextResponse.json({canCustomize:canCustomizeInterface(session.role,loggedIn),loggedIn,role:session.role||null});
  }catch{
    return NextResponse.json({canCustomize:false,error:'Unable to reach the authentication service.'},{status:503});
  }
}

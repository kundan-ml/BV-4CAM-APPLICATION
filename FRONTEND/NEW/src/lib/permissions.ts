import type {Role} from '@/types';

/** UI commissioning is deliberately separate from ordinary administration. */
export function canCustomizeInterface(role:unknown,loggedIn:boolean):boolean{
  return loggedIn&&role==='Superuser';
}

export function hasAdministratorAccess(role:Role|undefined):boolean{
  return role==='Administrator'||role==='Superuser';
}

export function hasServiceAccess(role:Role|undefined):boolean{
  return role==='Service'||hasAdministratorAccess(role);
}

export function datasetFolderPath(input: string): string {
  const path = input.trim().replace(/^"([^"]+)"$/, '$1');
  if (!/^file:/i.test(path)) return path;

  const url = new URL(path);
  if (url.search || url.hash) throw new Error('Use a file URL for the folder itself.');
  const pathname = decodeURIComponent(url.pathname);
  if (url.hostname && url.hostname !== 'localhost') return `\\\\${url.hostname}${pathname.replaceAll('/', '\\')}`;
  return /^\/[A-Za-z]:\//.test(pathname) ? pathname.slice(1).replaceAll('/', '\\') : pathname;
}

export async function readDatasetZip(address: string): Promise<File> {
  const url = new URL(address);
  if (!/^https?:$/.test(url.protocol) || url.username || url.password || !/\.zip$/i.test(url.pathname)) {
    throw new Error('Paste a folder path, file URL, or a direct HTTP(S) ZIP link.');
  }
  const response = await fetch(url, {credentials:'omit'});
  if (!response.ok) throw new Error(`Could not download the ZIP (HTTP ${response.status}).`);
  return new File([await response.blob()], 'inspection.zip', {type:'application/zip'});
}

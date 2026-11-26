/** Browser-facing origin; NextURL normalizes loopback IPs to localhost. */
export function requestOrigin(request: Request): string | null {
  try {
    const url = new URL(request.url);
    // TLS proxies must preserve Host and set one X-Forwarded-Proto value.
    // Never use X-Forwarded-Host: it must not authorize a foreign Origin.
    const forwardedProtocol = request.headers.get('x-forwarded-proto');
    const protocol = forwardedProtocol === null ? url.protocol : `${forwardedProtocol}:`;
    if (protocol !== 'http:' && protocol !== 'https:') return null;
    const host = request.headers.get('host');
    if (host === null) return `${protocol}//${url.host}`;
    if (!host || /[\s/\\?#@,]/.test(host)) return null;
    return new URL(`${protocol}//${host}`).origin;
  } catch {
    return null;
  }
}

/** Keep CSRF protection without comparing Origin to Next's internal hostname. */
export function isSameOriginMutation(request: Request): boolean {
  if (request.headers.get('sec-fetch-site') === 'cross-site') return false;
  const origin = request.headers.get('origin');
  // Native/server clients may omit browser headers; authentication still applies.
  if (origin === null) return true;
  try {
    const parsed = new URL(origin);
    return origin === parsed.origin && origin === requestOrigin(request);
  } catch {
    return false;
  }
}

'use client';

import { useEffect, useState } from 'react';
import { Minus } from 'lucide-react';

declare global {
  interface Window { __BV4CAM_DESKTOP_TOOLS__?: boolean }
}

export function DesktopMinimize() {
  const [available, setAvailable] = useState(false);
  useEffect(() => { setAvailable(window.__BV4CAM_DESKTOP_TOOLS__ === true); }, []);
  if (!available) return null;
  return (
    <button type="button" className="desktopMinimize" aria-label="Minimize application" title="Minimize application"
      onClick={() => { window.location.href = 'bv4cam-desktop://minimize/'; }}>
      <Minus size={16} aria-hidden="true" />
    </button>
  );
}

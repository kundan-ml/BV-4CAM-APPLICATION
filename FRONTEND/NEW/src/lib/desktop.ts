/** WebKitGTK has no built-in PDF viewer; keep a functional download on Linux. */
export function downloadPdfInsteadOfPreview(): boolean {
  return typeof window !== 'undefined' &&
    (window as Window & {__BV4CAM_DESKTOP_PLATFORM__?: string}).__BV4CAM_DESKTOP_PLATFORM__ === 'linux';
}

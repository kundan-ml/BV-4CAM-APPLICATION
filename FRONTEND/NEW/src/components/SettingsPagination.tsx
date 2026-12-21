import {useSyncExternalStore} from 'react';

const shortViewportQuery = '(max-height: 575px)';

export function useShortSettingsViewport() {
  return useSyncExternalStore(subscribeToViewport, isShortViewport, () => false);
}

function isShortViewport() {
  return window.matchMedia(shortViewportQuery).matches;
}

function subscribeToViewport(onChange: () => void) {
  const viewport = window.matchMedia(shortViewportQuery);
  viewport.addEventListener('change', onChange);
  return () => viewport.removeEventListener('change', onChange);
}

export function SettingsPagination({
  page, pageSize, total, onPage, label, disabled = false,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
  label: string;
  disabled?: boolean;
}) {
  if (total <= pageSize) return null;
  return (
    <div className="settingsPagination" role="group" aria-label={label}>
      <span aria-live="polite">{page * pageSize + 1}–{Math.min(total, (page + 1) * pageSize)} of {total}</span>
      <button type="button" disabled={disabled || page === 0} onClick={() => onPage(page - 1)}>Previous</button>
      <button type="button" disabled={disabled || (page + 1) * pageSize >= total} onClick={() => onPage(page + 1)}>Next</button>
    </div>
  );
}

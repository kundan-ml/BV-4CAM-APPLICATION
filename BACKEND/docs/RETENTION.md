# Retention assessment

`GET /api/v1/maintenance/retention?older_than_days=30` requires Service access
and Setup mode. It previews inspection datasets whose catalogue creation and
last valid inspection are both older than the cutoff. Setup datasets and
unreadable/incomplete history are excluded and reported.

Sizes cover the managed catalogue, result JSONL and preview cache only. Raw
uploaded images, external input folders, snapshots, recordings, accounts,
configuration and backups are retained. No delete endpoint or automatic
deletion schedule is enabled.

Automatic cleanup must wait for authoritative dataset ownership and a shared
deletion lease covering previews, archived job baselines and source references.
The preview does not imply that the displayed bytes can already be reclaimed.

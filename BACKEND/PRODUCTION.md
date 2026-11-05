# Backend production hardening

The application remains a single station service, with the existing FastAPI
contracts and ordered four-illumination frame boundary. HALCON and the selected
ML engine keep their independent worker lanes; recording pixels remains on the
separate durable image queue. This iteration does not alter model thresholds,
illumination selection, precision, augmentation, verdicts, or geometry.

## Resource boundaries

- Folder/ZIP copying, extraction, local-folder scanning, and chunk session disk
  work run on the dedicated `bv4cam-upload` lane: two executing callbacks and
  up to two submitted callbacks waiting, with backpressure before submission.
  This lane cannot occupy inference/result-commit executors. Physical disks and
  CPU are still shared. HTTP servers/proxies should also limit concurrent upload
  requests; waiting requests are not an unlimited-upload admission guarantee.
- Cancellation drains accepted upload work before closing its files or releasing
  its session lock. History clear returns 409 while an upload operation owns its
  stage. Chunk retries, partial-upload recovery and finish idempotence are retained.
- Multipart and expanded ZIP sizes are checked against the existing upload
  limit. Unsafe/duplicate portable paths are rejected, and failed unpublished
  multipart stages are removed. Local-path datasets are never copied or removed
  by the upload failure cleanup.
- Catalog cache: at most 16 models and 16 MiB of serialized source bytes. This is
  not a measurement/limit of Python heap bytes. Oversized catalogs work without
  caching. Fingerprints include inode, size, mtime and ctime. Callers receive deep
  model copies or fresh summaries, never shared mutable model state.
  A separate metadata cache retains up to 2,048 summaries / 4 MiB of serialized
  summary bytes, so listing many datasets does not churn the full-model cache.
- Latest-N JSONL reads seek backwards in 64 KiB blocks instead of scanning the
  full file. Existing physical-line limits, Unicode, CRLF, ordering, and the old
  zero/negative-limit behavior are retained. `limit=0` intentionally still means
  all results; avoid that for frequent polling on very large histories.
  Fixed-count striped file locks prevent readers seeing half-written JSON rows
  during an append or rerun reset; decoding happens after releasing the lock.
- Statistics retain the same JSON schema and 4,096-ID deduplication window.
  Failed saves roll back both counts and deduplication IDs so retry remains
  possible. Replacements and result appends now flush/fsync before completion;
  this durability has a disk-dependent cost and is not a zero-latency promise.
- An interrupted, unterminated JSONL tail is copied to an fsynced quarantine
  file before truncating only that tail. Complete-line corruption stays an
  explicit error. Quarantine failure preserves the original file unchanged.
  This is recovery, not a guarantee against every filesystem/power-loss mode.

## Job admission and completed-job retention

Optional backend `.env` or external configuration JSON settings:

```dotenv
MAX_ACTIVE_INSPECTION_JOBS=8
COMPLETED_JOB_CACHE_ENTRIES=64
COMPLETED_JOB_CACHE_ROWS=4096
```

These limits cover completed history in RAM, not the application's saved history.
Old terminal jobs and their result baselines are committed to
`storage/results/job_archive.sqlite3` before eviction. Original JSONL result APIs
are unchanged. Old job IDs remain queryable through HTTP and the per-job socket;
manual revisits can recover evicted baselines without rewriting batch JSONL.
Admin history clearing removes this archive with the other result files.

Active jobs, still-draining tasks, subscribed job sockets, and the newest visible
terminal snapshot are protected. Consequently the entry/row limits are **soft**
when these protected jobs exceed them. A current full-job snapshot is retained
for compatibility; one exceptionally large run and its reconnect response can
still be large. A future versioned paginated snapshot API is necessary to impose
a strict total memory/response cap without changing existing viewer behavior.

New batch admissions return 429 at the active-job limit; requesting the same
already-running dataset still returns its existing job. Archive write failure
retains committed results in RAM and stops new job admissions with 503 when
retention cannot be satisfied. Maintenance retries every 15 seconds without
holding the frame lock during archive IO. An ownership lease blocks history
clearing until that IO drains, and eviction eligibility is rechecked afterwards.
Correct the storage problem to resume; do
not delete the archive to conceal a disk error. Health reports `job_cache`, its
`archive_error`, and `active_upload_operations` alongside inference lane metrics.

## Operating model and acceptance

### Client authentication and desktop exit

Each browser/device has its own opaque HttpOnly, SameSite=Lax session cookie.
Only SHA-256 token hashes are stored in the account database. Login rotates the
current client token; logout revokes only that client. Expiration, disabled users
and role changes are checked server-side on each request. Shared station state
(operation mode, jobs, results) remains shared; privileges are not shared.
Modifying API actions require Operator or higher, with the existing stricter
Service/Administrator/Superuser checks retained. Anonymous dashboard reads and
live inspection streams remain available. Re-login after deploying this change;
legacy `session.json` is not an HTTP credential. Accounts/passwords are unchanged.

The Next.js proxy forwards cookies and UI-customization authorization explicitly,
marks cookies Secure on HTTPS, and rejects cross-origin mutations. Direct HTTPS
backend deployments can also set `SESSION_COOKIE_SECURE=true`. Configure allowed
CORS origins for direct clients; don't use wildcard origins with credentials.

Native desktop exit uses a separate, one-use 15-second ticket issued only to an
authenticated Administrator/Superuser and verified by the owned loopback API.
An old shared station login or a different browser's login cannot authorize exit.
Desktop startup invalidates old sessions to require a new login for each launch.
Build frontend/backend/desktop together; old native shells do not support this
handshake. Popup windows remain normally closable. No global keyboard hooks were
added and kiosk shortcut/fullscreen behavior is preserved.

### Request and disk budgets

The example external JSON and environment settings support:

```dotenv
MAX_HTTP_REQUESTS=128
MAX_WEBSOCKET_CONNECTIONS=64
MAX_FRAME_MB=128
MAX_CONCURRENT_IMPORTS=8
STORAGE_MIN_FREE_MB=256
REQUEST_BODY_TIMEOUT_S=120
SESSION_TTL_MINUTES=480
LOGIN_ATTEMPTS_PER_MINUTE=20
HALCON_STARTUP_TIMEOUT_S=60
HALCON_REQUEST_TIMEOUT_S=30
```

The ASGI middleware rejects anonymous modifying requests before parsing their
bodies. It bounds HTTP concurrency (503), full multipart/frame request concurrency
(429), and actual streamed body bytes (413), including bodies without a
Content-Length. Multipart non-file fields are capped at 8 KiB. The receive timeout
limits inactivity while reading a body, not whole inspection duration.
Import workers and live WebSocket connections are bounded independently; excess
WebSocket connections are rejected (1013). Import admission returns 429 at its
limit. Multipart/chunk/frame copies check disk space
before writes and return 507 near the configured reserve. This is not a physical
disk-space reservation against other processes, and it doesn't delete old data.
Login attempts are limited per observed host and username with bounded memory;
behind a proxy, clients sharing its host also share the host budget. Tune this
for the intended station/client count instead of trusting spoofed forwarding IPs.
Large request bodies also recheck space on the application and temporary-spool
drives during parsing. Put TMPDIR/TEMP on a suitable storage drive for large
multipart imports. Chunked uploads avoid full-size multipart temporary copies.

### Native engine supervision

HALCON runs in a persistent spawned child process with the same four paths,
algorithm, DLL/SO and JSON result contract. The dedicated rule-based lane owns
its requests. Startup and response waits have configurable deadlines. Timeout,
crash or protocol failure reaps the child and fails the current frame explicitly;
only the next frame can start a new child. No failed-frame retry/OK fallback is
performed. A parent-death watcher also stops the native child if its parent dies.
Model reset and normal shutdown close native children, including a bridge that
was initialized only for startup health. ML retains its independent worker.
Windows/Linux frozen packaging uses the existing `multiprocessing.freeze_support`
entrypoint; validate the rebuilt installer and licensed native runtime on targets.

Run one backend process per station. Multiple Uvicorn workers do not share the
native engine, coordinator, live subscriber state, or upload ownership. Horizontal
scaling requires separate station services plus a deliberately designed shared
broker/store; enabling multiple workers is not a substitute for that architecture.

Back up the configured data directory, including SQLite databases, with the
service stopped or SQLite-aware tooling. Monitor free space and recording queue
failures. Archiving limits RAM, not disk retention; saved history is not silently
deleted. Enforce network authentication/TLS and upload request limits at the
deployment boundary as appropriate for the workstation/LAN environment.

Verification commands, from `BACKEND` with the backend Python environment:

```bash
python -m unittest discover -s tests
python benchmark_backend_io.py
```

The benchmark uses temporary synthetic data, checks old/new output equivalence,
and reports warm-cache medians. It does not measure real inference or network
latency. Before production acceptance on each Windows/Linux target, test a
sustained inference+recording run, concurrent viewers/uploads, slow/full disk,
restart recovery, licence failures and graceful/abrupt shutdown. Unit tests and
local benchmarks do not certify target hardware or imply zero latency.

Remaining boundaries: complete current-job snapshots still have soft memory
limits; result JSONL, statistics and recording queue are separate persistence
steps, not one cross-store transaction. A versioned paginated stream and a
transactional inspection/outbox ledger require a separately planned migration.
Large admin history deletion is still synchronous (inspection must be idle).

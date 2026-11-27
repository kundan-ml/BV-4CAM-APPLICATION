"""Small frozen multiprocessing entrypoint; never starts the API or desktop."""

if __name__ == "__main__":
    import sys

    from app.core.process_bootstrap import record_worker_bootstrap

    record_worker_bootstrap("python-entry")
    from app.core.frozen_worker_imports import preserve_worker_imports

    preserve_worker_imports()
    import multiprocessing

    record_worker_bootstrap("entering-freeze-support")
    multiprocessing.freeze_support()
    # A worker is launched exclusively through multiprocessing's inherited IPC.
    # Running it directly must not start services or claim HALCON readiness.
    print("HALCON worker must be started by the inspection service.", file=sys.stderr)
    raise SystemExit(2)

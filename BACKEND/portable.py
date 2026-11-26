"""PyInstaller/source entrypoint. Do not import the API before CLI configuration."""

if __name__ == "__main__":
    import sys

    frozen_worker = bool(
        getattr(sys, "frozen", False)
        and len(sys.argv) > 1
        and sys.argv[1] == "--multiprocessing-fork"
    )
    if frozen_worker:
        from app.core.process_bootstrap import record_worker_bootstrap

        record_worker_bootstrap("python-entry")
    import multiprocessing

    if frozen_worker:
        record_worker_bootstrap("entering-freeze-support")
    multiprocessing.freeze_support()
    if sys.argv[1:] == ["--check-worker-bootstrap"]:
        from app.engines.halcon_bootstrap_check import run_bootstrap_check

        raise SystemExit(run_bootstrap_check())
    from launcher import main

    raise SystemExit(main())

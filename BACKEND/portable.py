"""PyInstaller/source entrypoint. Do not import the API before CLI configuration."""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from launcher import main
    raise SystemExit(main())

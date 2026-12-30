"""Set up a BV 4CAM offline bundle using only its Python, wheels and models."""

from __future__ import annotations

import argparse
import configparser
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import TextIO

LOG_STREAM: TextIO | None = None
PYTHON_VERSIONS = {"3.12": "3.12.16", "3.11": "3.11.18"}
MODEL_PATHS = {
    "detection": "models/ml/epoch54.pt",
    "detection-tiled": "models/ml-tiled/last.pt",
    "classification": "models/classification/Checkpoint-0148.hdf5",
}
MODEL_HASHES = {
    "detection": "c7ea97731d2a875427abf4ac7df2ed33ecc4f54af3681f3f60ef0b001763bff7",
    "detection-tiled": "afcb99f71a879864ec5a36badbd36462521b287a52c551151fc88ca474db924e",
    "classification": "abd10829e3a8e8f533dae2fbe87eda4c4cf3d210b2d6cc511f6a754be3824777",
}


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def python_executable(root: Path, *, venv: bool = False) -> Path:
    if os.name == "nt":
        return root / ("Scripts/python.exe" if venv else "python.exe")
    return root / "bin/python3"


def torch_requirements(profile: str) -> list[str]:
    return [f"torch==2.9.1+{profile}", f"torchvision==0.24.1+{profile}"]


def invoke(executable: Path, *args: str) -> None:
    environment = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"}
        and not k.upper().startswith("PIP_")
    }
    # Ignore workstation pip settings and never look for user-site packages.
    environment.update(PIP_CONFIG_FILE=os.devnull, PYTHONNOUSERSITE="1")
    subprocess.run(
        [str(executable), *args],
        env=environment,
        stdout=LOG_STREAM,
        stderr=LOG_STREAM,
        check=True,
    )


def probe(executable: Path, profile: str) -> bool:
    if not executable.is_file():
        return False
    statement = {
        "cpu": "import cv2, ultralytics, torch, torchvision; torch.ones(4).sum().item()",
        "cu128": 'import cv2, ultralytics, torch, torchvision; torch.ones(4, device="cuda").sum().item()',
        "classification-cpu": "import tensorflow as tf, h5py, PIL; tf.reduce_sum(tf.ones(4)).numpy()",
    }[profile]
    try:
        invoke(executable, "-I", "-c", statement)
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def has_nvidia_driver() -> bool:
    utility = shutil.which("nvidia-smi")
    if not utility:
        return False
    try:
        return (
            subprocess.run(
                [utility, "-L"], capture_output=True, timeout=10, check=False
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def installed_python(bundle: Path, target: Path, version: str) -> Path:
    source = bundle / "python" / version
    root = target / "python" / PYTHON_VERSIONS[version]
    executable = python_executable(root)
    if not executable.is_file():
        root.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root.parent) as temporary:
            pending = Path(temporary) / "python"
            shutil.copytree(source, pending, symlinks=True)
            pending.rename(root)
    return executable


def prepare_environment(bundle: Path, target: Path, profile: str) -> Path:
    classification = profile == "classification-cpu"
    version = "3.11" if classification else "3.12"
    root = target / ("classification-cpu" if classification else f"detection-{profile}")
    executable = python_executable(root, venv=True)
    if probe(executable, profile):
        return executable
    wheels = bundle / "wheels" / root.name
    if not wheels.is_dir():
        raise FileNotFoundError(f"Dependency folder is missing: {wheels}")
    base = installed_python(bundle, target, version)
    if not executable.is_file():
        invoke(base, "-I", "-m", "venv", str(root))
    requirements = (
        "requirements-classification.txt" if classification else "requirements-ml.txt"
    )
    pins = [] if classification else torch_requirements(profile)
    invoke(
        executable,
        "-I",
        "-m",
        "pip",
        "--disable-pip-version-check",
        "install",
        "--no-index",
        "--no-cache-dir",
        "--only-binary=:all:",
        "--find-links",
        str(wheels),
        "-r",
        str(bundle / requirements),
        *pins,
    )
    invoke(executable, "-I", "-m", "pip", "--disable-pip-version-check", "check")
    if not probe(executable, profile):
        raise RuntimeError(f"{profile} runtime failed the inference smoke test")
    return executable


def atomic_write(target: Path, source: Path | None = None, text: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        pending = Path(temporary) / target.name
        if source is not None:
            shutil.copyfile(source, pending)
        else:
            pending.write_text(text, encoding="utf-8")
        pending.replace(target)


def model_configuration(bundle: Path, data: Path, engine: str):
    stem = {"detection": "ml-inspection", "detection-tiled": "ml-inspection-tiled", "classification": "classification-inspection"}[engine]
    target = data / "config" / f"{stem}.json"
    ini_path = target.with_suffix(".ini")
    defaults = bundle / "config"
    if engine != "classification":
        source = ini_path if ini_path.is_file() else None
        if source is None:
            if not target.is_file():
                source = defaults / ini_path.name
            else:
                saved = json.loads(target.read_text(encoding="utf-8-sig"))
                legacy_path = "models/ml/epoch26.pt"
                # Replace an unconfigured legacy default when its old model
                # wasn't shipped, while preserving a user's working recipe.
                if (
                    saved.get("model_path") == legacy_path
                    and not (data / legacy_path).is_file()
                ):
                    legacy = json.loads(
                        (defaults / target.name).read_text(encoding="utf-8")
                    )
                    if saved == legacy:
                        source = defaults / ini_path.name
        if source is not None:
            ini = configparser.ConfigParser(interpolation=None)
            ini.optionxform = str
            ini.read(source, encoding="utf-8-sig")
            return ini_path, ini["model"], ini
    source = target if target.is_file() else defaults / target.name
    saved = json.loads(source.read_text(encoding="utf-8-sig"))
    if engine == "classification" and saved.get("model_path") == "models/classification/Checkpoint-0149.hdf5.pb":
        updated = json.loads((defaults / target.name).read_text(encoding="utf-8-sig"))
        backup = target.with_name("classification-inspection.before-0148.json")
        if not backup.exists():
            atomic_write(backup, source=target)
        saved["model_path"] = updated["model_path"]
        for item in saved["classes"]:
            if item["code"] == "NC" and item["threshold"] == 0.5:
                item["threshold"] = 0.90
        atomic_write(target, text=json.dumps(saved, indent=2) + "\n")
    return target, saved, None


def configure_model(bundle: Path, data: Path, engine: str, device: str) -> None:
    target, config, ini = model_configuration(bundle, data, engine)
    model = data / MODEL_PATHS[engine]
    if not model.exists():
        source = bundle / MODEL_PATHS[engine]
        if checksum(source) != MODEL_HASHES[engine]:
            raise ValueError(f"Invalid bundled checkpoint: {source.name}")
        atomic_write(model, source=source)

    profile = "classification-cpu" if engine == "classification" else "cpu"
    configured = config.get("python_executable", "")
    if configured:
        # Workstation-managed environments and model settings take precedence.
        existing = Path(os.path.expandvars(configured)).expanduser()
        if not existing.is_absolute():
            existing = data / existing
        current = config.get("device", "cpu")
        current_profile = (
            "cu128" if engine != "classification" and current == "0" else profile
        )
        matches_request = (
            engine == "classification"
            or device == "auto"
            or current_profile == ("cu128" if device == "cuda" else "cpu")
        )
        if matches_request and probe(existing, current_profile):
            print(f"{engine}: existing runtime verified", flush=True)
            return

    runtime = data / "ml-runtime"
    if engine != "classification" and (
        device == "cuda" or device == "auto" and has_nvidia_driver()
    ):
        try:
            executable = prepare_environment(bundle, runtime, "cu128")
            profile = "cu128"
        except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
            if device == "cuda":
                raise
            print(f"CUDA probe failed ({error}). Installing CPU inference.", flush=True)
            executable = prepare_environment(bundle, runtime, profile)
    else:
        executable = prepare_environment(bundle, runtime, profile)
    if not config.get("model_path"):
        config["model_path"] = MODEL_PATHS[engine]
    config["python_executable"] = str(executable)
    config["device"] = "0" if profile == "cu128" else "cpu"
    if ini:
        contents = io.StringIO()
        ini.write(contents)
        serialized = contents.getvalue()
    else:
        serialized = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    atomic_write(target, text=serialized)
    print(f"{engine}: {profile} runtime verified", flush=True)


def halcon_runtime_arch(root: Path) -> str | None:
    version = root / "version.txt"
    if not version.is_file() or not version.read_text(
        encoding="utf-8-sig"
    ).strip().startswith("26.05."):
        return None
    if all(
        (root / "bin/x64-win64" / f"{name}.dll").is_file()
        for name in ("halcon", "halconcpp", "hdevenginecpp")
    ):
        return "x64-win64"
    if all(
        (root / "lib/x64-linux" / f"lib{name}.so.26.05.0").is_file()
        for name in ("halcon", "halconcpp", "hdevenginecpp")
    ):
        return "x64-linux"
    return None


def extract_halcon(archive: Path, root: Path) -> None:
    """Extract an authorised, licence-free runtime tree for the current platform."""
    with tarfile.open(archive, "r:gz") as stream:
        for member in stream.getmembers():
            path = Path(member.name)
            if any(
                part.casefold() in {"license", "licence", "licenses", "licences"}
                for part in path.parts
            ) or path.suffix.casefold() in {".lic", ".dat"}:
                raise ValueError(
                    "HALCON archive must exclude licence folders and licence files"
                )
        stream.extractall(root, filter="data")
    expected = "x64-win64" if os.name == "nt" else "x64-linux"
    if halcon_runtime_arch(root) != expected:
        raise ValueError(
            f"Expected HALCON 26.05 Progress {expected} libraries and version.txt at the archive root"
        )


def install_halcon(bundle: Path, data: Path) -> None:
    archive = bundle / "halcon-runtime.tar.gz"
    target = data / "halcon" / "runtime"
    if not archive.is_file() or target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        pending = Path(temporary) / "runtime"
        extract_halcon(archive, pending)
        pending.rename(target)
    print(
        "Side-by-side HALCON runtime installed. Select this workstation's licence on first launch.",
        flush=True,
    )


def main() -> None:
    global LOG_STREAM
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--log", action="store_true")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    args = parser.parse_args()
    data = args.data.expanduser().resolve()
    if args.log:
        logs = data / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        LOG_STREAM = (logs / "offline-runtime-setup.log").open(
            "a", encoding="utf-8", buffering=1
        )
        sys.stdout = sys.stderr = LOG_STREAM
    bundle = Path(__file__).resolve().parent
    install_halcon(bundle, data)
    for engine in MODEL_PATHS:
        configure_model(bundle, data, engine, args.device)


if __name__ == "__main__":
    main()

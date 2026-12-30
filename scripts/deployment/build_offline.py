"""Assemble a platform-native deployment from a verified desktop artifact."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from install_runtime import (
    MODEL_HASHES,
    MODEL_PATHS,
    PYTHON_VERSIONS,
    checksum,
    configure_model,
    extract_halcon,
    invoke,
    python_executable,
    torch_requirements,
)

ROOT = Path(__file__).resolve().parents[2]
PYTHON_RELEASE = "20261215"
PYTHON_ARCHIVE = {
    "windows": (
        "x86_64-pc-windows-msvc",
        {
            "3.12": "b5bd28026facbca690b9bd546d98e638a1fa9351298de0896f0d31073c4e7a81",
            "3.11": "5a58e2f6b1dae96d8c6494b9d6452ef428498a6513a6097a157a6569f7aeb489",
        },
    ),
    "linux": (
        "x86_64-unknown-linux-gnu",
        {
            "3.12": "bcf13b51a5db1de95ae4e72498c0d46f14dd79a7fee55b58cb7f4166687b9093",
            "3.11": "ef9f5f57239a37e2b2cb0d8b46224e0d42726a6cf052eb66031674138bc35388",
        },
    ),
}


def stage_python(root: Path, platform: str, version: str) -> Path:
    triple, hashes = PYTHON_ARCHIVE[platform]
    asset = f"cpython-{PYTHON_VERSIONS[version]}%2B{PYTHON_RELEASE}-{triple}-install_only.tar.gz"
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        response_url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{asset}"
        archive = scratch / "python.tar.gz"
        subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--silent",
                "--show-error",
                "--retry",
                "2",
                "--connect-timeout",
                "15",
                "--max-time",
                "600",
                "--output",
                str(archive),
                response_url,
            ],
            check=True,
        )
        if checksum(archive) != hashes[version]:
            raise ValueError(
                f"Standalone Python {version} failed checksum verification"
            )
        with tarfile.open(archive, "r:gz") as stream:
            stream.extractall(scratch, filter="data")
        destination = root / "python" / version
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(scratch / "python", destination, symlinks=True)
    executable = python_executable(destination)
    invoke(
        executable, "-I", "-c", "import struct, venv; assert struct.calcsize('P') == 8"
    )
    return executable


def wheelhouse(runtime: Path, detection: Path, classification: Path) -> None:
    for profile in ("cpu", "cu128", "classification-cpu"):
        is_classification = profile == "classification-cpu"
        name = profile if is_classification else f"detection-{profile}"
        target = runtime / "wheels" / name
        target.mkdir(parents=True)
        requirements = runtime / (
            "requirements-classification.txt"
            if is_classification
            else "requirements-ml.txt"
        )
        executable = classification if is_classification else detection
        pip = ("-I", "-m", "pip", "--disable-pip-version-check")
        options = ["--index-url", "https://pypi.org/simple"]
        pins = [] if is_classification else torch_requirements(profile)
        if not is_classification:
            options += [
                "--extra-index-url",
                f"https://download.pytorch.org/whl/{profile}",
            ]
        invoke(
            executable,
            *pip,
            "download",
            "--no-cache-dir",
            "--only-binary=:all:",
            "--dest",
            str(target),
            *options,
            "-r",
            str(requirements),
            *pins,
        )
        invoke(
            executable,
            *pip,
            "install",
            "--dry-run",
            "--ignore-installed",
            "--no-index",
            "--find-links",
            str(target),
            "-r",
            str(requirements),
            *pins,
        )


def smoke_worker(executable: Path, data: Path, engine: str, frame: Path) -> None:
    command = [str(executable), "-u", str(ROOT / "BACKEND/ml_worker.py"), engine]
    images = {"h": str(frame)}
    if engine != "classification":
        fourth = frame.with_name(frame.name.replace(".h.bmp", ".p.bmp"))
        shutil.copyfile(
            frame, fourth
        )  # Separate synthetic fixture for the second view.
        images["p"] = str(fourth)
    probe = subprocess.run(
        command,
        input=json.dumps({"images": images}) + "\n",
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
        timeout=240,
        env={**os.environ, "LENS_DATA_DIR": str(data)},
    )
    prefix = "BV4CAM_ML_RESULT "
    response = next(
        (
            line[len(prefix) :]
            for line in probe.stdout.splitlines()
            if line.startswith(prefix)
        ),
        "{}",
    )
    outcome = json.loads(response)
    if "result" not in outcome:
        raise ValueError(
            f"{engine} worker did not inspect the offline smoke image: {outcome}\n{probe.stderr}"
        )
    print(
        f"{engine}: packaged checkpoint loaded and inspected one synthetic frame",
        flush=True,
    )


def assemble(platform: str, installers: Path, inputs: Path, output: Path) -> None:
    runtime = output / "Runtime"
    for engine, relative in MODEL_PATHS.items():
        source = inputs / Path(relative).name
        if not source.is_file() or checksum(source) != MODEL_HASHES[engine]:
            raise ValueError(
                f"Missing or incorrect private deployment input: {source.name}"
            )
        model = runtime / relative
        model.parent.mkdir(parents=True)
        shutil.copyfile(source, model)
    for pattern in (
        ("*-setup.exe",) if platform == "windows" else ("*.deb", "*.AppImage")
    ):
        matches = list(installers.rglob(pattern))
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one desktop package matching {pattern}")
        target = output / matches[0].name
        shutil.copy2(matches[0], target)
        if target.suffix == ".AppImage":
            target.chmod(0o755)
    config = runtime / "config"
    config.mkdir()
    shutil.copyfile(
        ROOT / "BACKEND/config/ml-inspection.example.ini", config / "ml-inspection.ini"
    )
    for name in ("ml-inspection.json", "ml-inspection-tiled.ini", "classification-inspection.json"):
        shutil.copyfile(ROOT / "BACKEND/config" / name, config / name)
    for name in ("requirements-ml.txt", "requirements-classification.txt"):
        shutil.copyfile(ROOT / "BACKEND" / name, runtime / name)
    shutil.copyfile(
        Path(__file__).with_name("install_runtime.py"), runtime / "install_runtime.py"
    )
    shutil.copyfile(ROOT / "OFFLINE_DEPLOYMENT.md", output / "OFFLINE_DEPLOYMENT.md")
    wrappers = (
        ("Install-BV4CAM.cmd", "Repair-ML-Windows.cmd")
        if platform == "windows"
        else ("Install-BV4CAM.sh",)
    )
    for name in wrappers:
        shutil.copy2(Path(__file__).with_name(name), output / name)

    halcon = inputs / f"halcon-26.05-progress-{platform}-x64.tar.gz"
    if halcon.is_file():
        with tempfile.TemporaryDirectory() as directory:
            extract_halcon(halcon, Path(directory))
        shutil.copyfile(halcon, runtime / "halcon-runtime.tar.gz")
    else:
        print(
            "No authorised HALCON runtime archive was supplied for this platform.",
            flush=True,
        )

    detection = stage_python(runtime, platform, "3.12")
    classification = stage_python(runtime, platform, "3.11")
    wheelhouse(runtime, detection, classification)
    # Exercise the same offline installation used on a receiving PC, with an
    # empty data directory and no reliance on the CI interpreter's packages.
    with tempfile.TemporaryDirectory() as directory:
        data = Path(directory)
        for engine in MODEL_PATHS:
            configure_model(runtime, data, engine, "cpu")
        detection_env = python_executable(data / "ml-runtime/detection-cpu", venv=True)
        classification_env = python_executable(
            data / "ml-runtime/classification-cpu", venv=True
        )
        frame = data / "smoke.h.bmp"
        invoke(
            classification_env,
            "-I",
            "-c",
            "from PIL import Image; import sys; Image.new('L', (800,680), 128).save(sys.argv[1])",
            str(frame),
        )
        smoke_worker(detection_env, data, "detection", frame)
        tile_frame = data / "tiled-smoke.h.bmp"
        invoke(
            classification_env, "-I", "-c",
            "from PIL import Image; import sys; Image.new('L', (2448,2048), 128).save(sys.argv[1])",
            str(tile_frame),
        )
        smoke_worker(detection_env, data, "detection-tiled", tile_frame)
        smoke_worker(classification_env, data, "classification", frame)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=PYTHON_ARCHIVE, required=True)
    parser.add_argument("--installers", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    native = "windows" if os.name == "nt" else "linux"
    if args.platform != native:
        parser.error(f"Run this build on native {args.platform}")
    if args.output.exists():
        parser.error("Choose a new deployment output directory")
    assemble(args.platform, args.installers, args.inputs, args.output)


if __name__ == "__main__":
    main()

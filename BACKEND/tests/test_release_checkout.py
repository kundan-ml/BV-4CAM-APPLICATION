"""Verify Windows-style Git checkout preserves every manifest-locked input."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("git"), "Git is required for checkout regression")
class ReleaseCheckoutTests(unittest.TestCase):
    def test_autocrlf_checkout_preserves_manifest_hashes(self):
        manifest = json.loads((ROOT / "NATIVE_MANIFEST.json").read_text(encoding="utf-8"))
        inputs = [(item["source_path"], item["sha256"]) for item in manifest["algorithms"]]
        inputs += [(item["path"], item["sha256"]) for item in manifest["binaries"]]
        inputs.append((manifest["source"]["bridge_source_path"],
                       manifest["source"]["bridge_source_sha256"]))
        with tempfile.TemporaryDirectory(prefix="release-checkout-") as directory:
            staging = Path(directory) / "repository"
            staging.mkdir()

            def git(*args):
                return subprocess.run(
                    ["git", "-c", "core.autocrlf=true", *args], cwd=staging,
                    check=True, capture_output=True, text=True,
                )

            git("init")
            shutil.copyfile(ROOT / ".gitattributes", staging / ".gitattributes")
            for name, _ in inputs:
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            git("add", "--", ".gitattributes", *[name for name, _ in inputs])
            checkout = Path(directory) / "windows-checkout"
            checkout.mkdir()
            git("checkout-index", "--all", "--prefix=" + checkout.as_posix() + "/")
            for name, expected in inputs:
                with self.subTest(path=name):
                    actual = hashlib.sha256((checkout / name).read_bytes()).hexdigest()
                    self.assertEqual(actual, expected)

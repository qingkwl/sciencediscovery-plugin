"""Build and upgrade consistency checks for the shipped extension archive."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

BASE = Path(__file__).resolve().parents[1]
VERSION_LINE = "ScienceDiscovery-"


def copy_project(destination):
    shutil.copytree(
        BASE / "package",
        destination / "package",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(BASE / "build.py", destination / "build.py")
    return destination


def run_build(directory):
    return subprocess.run(
        [sys.executable, "build.py"],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=120,
    )


class Build(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.version = json.loads(
            (BASE / "package/manifest.json").read_text(encoding="utf-8")
        )["package"]["version"]

    def test_deterministic_zip_and_whitelist(self):
        project = copy_project(self.root / "project")
        (project / "package" / "notes.txt").write_text("not shipped", encoding="utf-8")
        (project / "package" / "plugins" / "research" / "__pycache__").mkdir(
            parents=True, exist_ok=True
        )
        (project / "package" / "plugins" / "research" / "__pycache__" / "x.pyc").write_bytes(b"x")
        first = run_build(project)
        self.assertEqual(first.returncode, 0, first.stderr)
        name, size, digest = first.stdout.split()
        self.assertEqual(name, f"{VERSION_LINE}{self.version}.zip")
        archive = project / name
        self.assertEqual(int(size), archive.stat().st_size)
        self.assertEqual(digest, hashlib.sha256(archive.read_bytes()).hexdigest())
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            infos = z.infolist()
        self.assertIn("manifest.json", names)
        self.assertIn("plugins/research/manifest.json", names)
        self.assertNotIn("notes.txt", names)
        self.assertFalse(any("__pycache__" in n for n in names))
        for info in infos:
            self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0), info.filename)
            self.assertEqual(info.create_system, 3, info.filename)
            self.assertEqual(info.external_attr, 0o100644 << 16, info.filename)
            self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED, info.filename)
        first_bytes = archive.read_bytes()
        second = run_build(project)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first_bytes, archive.read_bytes())

    def test_rejects_version_mismatch_and_symlink(self):
        project = copy_project(self.root / "mismatch")
        brand = project / "package/plugins/brand/manifest.json"
        info = json.loads(brand.read_text(encoding="utf-8"))
        info["package"]["version"] = "9.9.9"
        brand.write_text(json.dumps(info), encoding="utf-8")
        mismatch = run_build(project)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertIn("Version mismatch in plugins/brand", mismatch.stderr)

        project = copy_project(self.root / "symlink")
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        os.symlink(outside, project / "package/plugins/research/leak.json")
        leak = run_build(project)
        self.assertNotEqual(leak.returncode, 0)
        self.assertIn("plugins/research/leak.json", leak.stderr)

    def test_zip_manifest_versions_match_file_name(self):
        archive = BASE / f"{VERSION_LINE}{self.version}.zip"
        self.assertTrue(archive.is_file(), archive)
        with zipfile.ZipFile(archive) as z:
            versions = {
                path: json.loads(z.read(path))["package"]["version"]
                for path in (
                    "manifest.json",
                    "plugins/brand/manifest.json",
                    "plugins/research/manifest.json",
                )
            }
        self.assertEqual(set(versions.values()), {self.version})
        self.assertEqual(archive.name, f"{VERSION_LINE}{self.version}.zip")


if __name__ == "__main__":
    unittest.main()

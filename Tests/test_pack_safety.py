#!/usr/bin/env python3
"""Regression tests for the pack-safety primitives (stdlib only, no network, no Unity).

Run from the repository root:
    python3 -m unittest discover -s Tests -p 'test_*.py' -v
"""
from __future__ import annotations
import importlib.util
import hashlib
import json
import sys
import types
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNPACK = ROOT / "Devpani_217AM" / "Tools" / "unpack_phone_parts.py"
FETCH = ROOT / ".github" / "scripts" / "fetch_drive_parts.py"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_module_from_bytes(name: str, source: bytes):
    """Load a stdlib-only tool that is only available inside Part01 locally."""
    module = types.ModuleType(name)
    module.__file__ = f"<{name}>"
    sys.modules[name] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)  # noqa: S102 - trusted repo source
    return module


def unpack_source() -> bytes:
    if UNPACK.is_file():
        return UNPACK.read_bytes()
    with zipfile.ZipFile(ROOT / "Devpani_Phone_Part01.zip", "r") as zf:
        return zf.read("Devpani_217AM/Tools/unpack_phone_parts.py")


class SafeMemberTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.unpack = load_module_from_bytes("unpack_phone_parts_under_test", unpack_source())

    def test_accepts_project_relative_member(self):
        member = self.unpack.safe_member("Devpani_217AM/Assets/Devpani/Scripts/Runtime/UI/DevpaniUI.cs")
        self.assertEqual(member.parts[0], "Devpani_217AM")
        self.assertEqual(member.parts[-1], "DevpaniUI.cs")

    def test_rejects_traversal_absolute_backslash_and_escape(self):
        for name in (
            "../escape.txt",
            "Devpani_217AM/../../escape.txt",
            "/etc/passwd",
            "C:/Windows/System32/x.dll",
            "Devpani_217AM\\..\\escape.txt",
            "Devpani_217AM//Tools/x.py",
            "Other/Devpani_217AM/x.py",
            "",
            "Devpani_217AM/\x00evil",
        ):
            with self.subTest(name=name):
                with self.assertRaises(SystemExit):
                    self.unpack.safe_member(name)


class BootManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.unpack = load_module_from_bytes("unpack_phone_parts_under_test_manifest", unpack_source())

    def _zip(self, directory: Path, symlink_manifest: bool = False) -> Path:
        path = directory / "Devpani_Phone_Part01.zip"
        manifest = json.dumps({
            "format": 2,
            "parts": [{"name": "Devpani_Phone_Part01.zip", "fileCount": 1, "rawBytes": 0}],
            "files": {},
        }).encode("utf-8")
        with zipfile.ZipFile(path, "w") as zf:
            info = zipfile.ZipInfo("Devpani_217AM/Tools/phone_parts_manifest.json")
            info.compress_type = zipfile.ZIP_DEFLATED
            if symlink_manifest:
                info.external_attr = (0o120777 << 16) | 0xA1FF
            zf.writestr(info, manifest)
        return path

    def test_loads_manifest_and_reports_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._zip(Path(tmp))
            manifest, meta = self.unpack.load_boot_manifest(path)
            self.assertEqual(manifest["format"], 2)
            self.assertEqual(meta["size"], len(json.dumps({
                "format": 2,
                "parts": [{"name": "Devpani_Phone_Part01.zip", "fileCount": 1, "rawBytes": 0}],
                "files": {},
            }).encode("utf-8")))

    def test_rejects_symlink_manifest_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._zip(Path(tmp), symlink_manifest=True)
            with self.assertRaises(SystemExit):
                self.unpack.load_boot_manifest(path)


class ExpectedPartHashesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.unpack = load_module_from_bytes("unpack_phone_parts_under_test_hashes", unpack_source())

    def test_index_wins_over_sha_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digest = hashlib.sha256(b"new-pack").hexdigest()
            (root / "Devpani_Drive_Parts_Index.json").write_text(json.dumps({
                "files": [{"name": "Devpani_Phone_Part01.zip", "bytes": 111, "sha256": "b" * 64}]
            }), encoding="utf-8")
            (root / "Devpani_Phone_Parts_SHA256.txt").write_text(
                f"{digest}  Devpani_Phone_Part01.zip  1234 bytes\n", encoding="utf-8"
            )
            expected = self.unpack.load_expected_part_hashes(root)
            self.assertEqual(expected["Devpani_Phone_Part01.zip"], (111, "b" * 64))

    def test_sha_file_fills_parts_missing_from_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digest = hashlib.sha256(b"legacy-pack").hexdigest()
            (root / "Devpani_Phone_Parts_SHA256.txt").write_text(
                f"{digest}  Devpani_Phone_Part02.zip  4321 bytes\n", encoding="utf-8"
            )
            expected = self.unpack.load_expected_part_hashes(root)
            self.assertEqual(expected["Devpani_Phone_Part02.zip"], (4321, digest))


class IndexValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fetch = load_module("fetch_drive_parts_under_test", FETCH)

    def _write(self, root: Path, payload: dict) -> Path:
        path = root / "Devpani_Drive_Parts_Index.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def _payload(self, total_zip_bytes):
        return {
            "totalZipBytes": total_zip_bytes,
            "files": [
                {"name": "Devpani_Phone_Part01.zip", "bytes": 10, "sha256": "a" * 64, "file_id": "abc12345"},
                {"name": "Devpani_Phone_Part02.zip", "bytes": 20, "sha256": "b" * 64, "file_id": "def67890"},
            ],
        }

    def test_rejects_total_zip_byte_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), self._payload(999))
            with self.assertRaises(self.fetch.FetchError):
                self.fetch.load_index(path)

    def test_rejects_duplicate_filenames(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(30)
            payload["files"][1]["name"] = payload["files"][0]["name"]
            path = self._write(Path(tmp), payload)
            with self.assertRaises(self.fetch.FetchError):
                self.fetch.load_index(path)

    def test_rejects_non_hex_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(30)
            payload["files"][0]["sha256"] = "not-a-digest"
            path = self._write(Path(tmp), payload)
            with self.assertRaises(self.fetch.FetchError):
                self.fetch.load_index(path)

    def test_verified_local_part_is_skipped_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"PK\x03\x04" + b"payload"
            (root / "Devpani_Phone_Part01.zip").write_bytes(data)
            result = self.fetch.fetch_one({
                "name": "Devpani_Phone_Part01.zip",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "file_id": "unused",
            }, root, 0, 1.0, "")
            self.assertIn("SKIP verified", result)


if __name__ == "__main__":
    unittest.main()

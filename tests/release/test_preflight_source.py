from __future__ import annotations

import hashlib
import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/release"))
import preflight_source as preflight


class SourcePreflightTests(unittest.TestCase):
    def archive(self, root: Path, version: str, member: str = "README") -> Path:
        archive = root / "source.tar.gz"
        with tarfile.open(archive, "w:gz") as handle:
            directory = tarfile.TarInfo(f"redis-{version}")
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            handle.addfile(directory)
            entry = tarfile.TarInfo(f"redis-{version}/{member}")
            entry.mode = 0o644
            entry.size = 4
            handle.addfile(entry, io.BytesIO(b"test"))
        return archive

    def test_verified_archive_is_checked_without_mutating_input(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = self.archive(Path(temp), "7.4.12")
            original = archive.read_bytes()
            result = preflight.preflight(archive, hashlib.sha256(original).hexdigest(), "7.4.12")
            self.assertTrue(result.startswith("not-required:"))
            self.assertEqual(archive.read_bytes(), original)

    def test_bad_checksum_and_traversal_fail_before_extraction(self):
        for member in ("README", "../escape"):
            with self.subTest(member=member), tempfile.TemporaryDirectory() as temp:
                archive = self.archive(Path(temp), "7.4.12", member)
                digest = "0" * 64 if member == "README" else hashlib.sha256(archive.read_bytes()).hexdigest()
                with mock.patch.object(preflight.subprocess, "run") as run:
                    with self.assertRaises(preflight.ContractError):
                        preflight.preflight(archive, digest, "7.4.12")
                    run.assert_not_called()

    def test_unknown_maintenance_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = self.archive(Path(temp), "8.2.12")
            with self.assertRaises(preflight.FixError):
                preflight.preflight(archive, hashlib.sha256(archive.read_bytes()).hexdigest(), "8.2.12")

    def test_extraction_timeout_cleans_temporary_tree(self):
        directories = []
        def timeout(command, **kwargs):
            directories.append(Path(command[-1]))
            self.assertTrue(directories[-1].is_dir())
            raise preflight.subprocess.TimeoutExpired(command, 120)
        with tempfile.TemporaryDirectory() as temp:
            archive = self.archive(Path(temp), "7.4.12")
            with mock.patch.object(preflight.subprocess, "run", side_effect=timeout):
                with self.assertRaises(preflight.subprocess.TimeoutExpired):
                    preflight.preflight(archive, hashlib.sha256(archive.read_bytes()).hexdigest(), "7.4.12")
        self.assertEqual(len(directories), 1)
        self.assertFalse(directories[0].exists())

    def test_workflow_preflight_blocks_both_build_paths(self):
        workflow = (ROOT / ".github/workflows/build-all-platforms.yml").read_text()
        self.assertLess(workflow.index("Preflight reviewed source patches"), workflow.index("\n  build:"))
        self.assertIn("needs: prepare", workflow.split("\n  build:", 1)[1].split("\n  service_test:", 1)[0])
        self.assertIn("needs: prepare", workflow.split("\n  platform_build:", 1)[1].split("\n  release_acceptance:", 1)[0])
        build = (ROOT / "scripts/linux/build-redis.sh").read_text()
        self.assertLess(build.index('redis_test_fix_status="$('), build.index('make -j'))

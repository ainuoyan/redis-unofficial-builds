from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/release"))

import full_release_metadata  # noqa: E402
import verify_attestations  # noqa: E402


REPO = "ainuoyan/redis-unofficial-builds"
CERT_IDENTITY = (
    "https://github.com/ainuoyan/redis-unofficial-builds/"
    ".github/workflows/build-all-platforms.yml@refs/heads/main"
)
SIGNER_DIGEST = "a" * 40
SOURCE_DIGEST = "a" * 40
SOURCE_REF = "refs/heads/main"


def populate_full_release_dir(asset_dir: Path, version: str = "8.0.2") -> list[Path]:
    asset_dir.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    for name in sorted(full_release_metadata.expected_release_names(version)):
        path = asset_dir / name
        path.write_text(f"fixture:{name}\n", encoding="utf-8")
        created.append(path)
    return created


class VerifyAttestationsTests(unittest.TestCase):
    def test_collect_checks_builds_21_provenance_and_9_sbom_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            asset_dir = Path(tmp) / "release-assets"
            populate_full_release_dir(asset_dir)

            checks = verify_attestations.collect_verification_checks(asset_dir)

            provenance = [
                c
                for c in checks
                if c.predicate_type == verify_attestations.SLSA_PROVENANCE_PREDICATE
            ]
            sbom = [
                c
                for c in checks
                if c.predicate_type == verify_attestations.SPDX_SBOM_PREDICATE
            ]
            self.assertEqual(len(checks), 30)
            self.assertEqual(len(provenance), 21)
            self.assertEqual(len(sbom), 9)
            self.assertEqual(
                sum(1 for c in sbom if c.asset.name.endswith(".tar.gz")), 8
            )
            self.assertEqual(
                sum(1 for c in sbom if c.asset.name.endswith(".zip")), 1
            )

    def test_build_verify_command_passes_all_security_flags(self) -> None:
        asset = Path("release-assets/Redis-8.0.2-linux-glibc2.28-x64.tar.gz")
        cmd = verify_attestations.build_verify_command(
            asset=asset,
            repo=REPO,
            cert_identity=CERT_IDENTITY,
            signer_digest=SIGNER_DIGEST,
            source_digest=SOURCE_DIGEST,
            source_ref=SOURCE_REF,
            predicate_type=verify_attestations.SLSA_PROVENANCE_PREDICATE,
        )
        self.assertEqual(
            cmd,
            [
                "gh",
                "attestation",
                "verify",
                str(asset),
                "--repo",
                REPO,
                "--cert-identity",
                CERT_IDENTITY,
                "--signer-digest",
                SIGNER_DIGEST,
                "--source-digest",
                SOURCE_DIGEST,
                "--source-ref",
                SOURCE_REF,
                "--predicate-type",
                verify_attestations.SLSA_PROVENANCE_PREDICATE,
                "--deny-self-hosted-runners",
            ],
        )

    def test_bounded_concurrency_enforces_worker_cap_and_runs_in_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            asset_dir = Path(tmp) / "release-assets"
            populate_full_release_dir(asset_dir)

            lock = threading.Lock()
            active = 0
            peak_active = 0
            invocations: list[list[str]] = []

            def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                nonlocal active, peak_active
                with lock:
                    active += 1
                    peak_active = max(peak_active, active)
                    invocations.append(list(cmd))
                try:
                    time.sleep(0.03)
                finally:
                    with lock:
                        active -= 1
                return subprocess.CompletedProcess(cmd, 0, "", "")

            results = verify_attestations.verify_attestations(
                asset_dir=asset_dir,
                repo=REPO,
                cert_identity=CERT_IDENTITY,
                signer_digest=SIGNER_DIGEST,
                source_digest=SOURCE_DIGEST,
                source_ref=SOURCE_REF,
                attempts=3,
                max_workers=4,
                retry_base_delay=0.0,
                runner=fake_runner,
            )

            self.assertEqual(len(results), 30)
            self.assertTrue(all(result.ok for result in results))
            self.assertEqual(len(invocations), 30)
            self.assertGreater(peak_active, 1)
            self.assertLessEqual(peak_active, 4)

    def test_transient_failures_retry_with_linear_backoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            asset_dir = Path(tmp) / "release-assets"
            asset_dir.mkdir()
            archive = asset_dir / "Redis-8.0.2-linux-glibc2.28-x64.tar.gz"
            archive.write_text("archive", encoding="utf-8")

            attempts_by_key: dict[tuple[str, str], int] = {}
            sleeps: list[float] = []
            lock = threading.Lock()

            def flaky_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                asset_arg = cmd[3]
                predicate_arg = cmd[cmd.index("--predicate-type") + 1]
                key = (asset_arg, predicate_arg)
                with lock:
                    attempts_by_key[key] = attempts_by_key.get(key, 0) + 1
                    attempt_num = attempts_by_key[key]
                if (
                    predicate_arg == verify_attestations.SPDX_SBOM_PREDICATE
                    and attempt_num < 3
                ):
                    return subprocess.CompletedProcess(
                        cmd, 1, "", "HTTP 502 Bad Gateway"
                    )
                return subprocess.CompletedProcess(cmd, 0, "", "")

            results = verify_attestations.verify_attestations(
                asset_dir=asset_dir,
                repo=REPO,
                cert_identity=CERT_IDENTITY,
                signer_digest=SIGNER_DIGEST,
                source_digest=SOURCE_DIGEST,
                source_ref=SOURCE_REF,
                attempts=3,
                max_workers=2,
                retry_base_delay=2.0,
                runner=flaky_runner,
                sleep_fn=sleeps.append,
            )

            self.assertEqual(len(results), 2)
            self.assertTrue(all(result.ok for result in results))
            sbom_result = next(
                r
                for r in results
                if r.check.predicate_type == verify_attestations.SPDX_SBOM_PREDICATE
            )
            self.assertEqual(sbom_result.attempts, 3)
            self.assertEqual(sleeps, [2.0, 4.0])

    def test_fail_closed_reports_failing_asset_and_predicate_via_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            asset_dir = tmp_path / "release-assets"
            asset_dir.mkdir()
            good_archive = asset_dir / "Redis-8.0.2-linux-glibc2.28-x64.tar.gz"
            bad_manifest = asset_dir / "manifest.json"
            good_archive.write_text("archive", encoding="utf-8")
            bad_manifest.write_text("{}", encoding="utf-8")

            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "if 'manifest.json' in sys.argv[3]:\n"
                "    sys.stderr.write('digest mismatch for manifest.json\\n')\n"
                "    sys.exit(1)\n"
                "sys.exit(0)\n",
                encoding="utf-8",
            )
            fake_gh.chmod(fake_gh.stat().st_mode | stat.S_IXUSR)

            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{old_path}"
            try:
                stdout = io.StringIO()
                stderr = io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    stderr
                ):
                    code = verify_attestations.main(
                        [
                            "--asset-dir",
                            str(asset_dir),
                            "--repo",
                            REPO,
                            "--cert-identity",
                            CERT_IDENTITY,
                            "--signer-digest",
                            SIGNER_DIGEST,
                            "--source-digest",
                            SOURCE_DIGEST,
                            "--source-ref",
                            SOURCE_REF,
                            "--deny-self-hosted-runners",
                            "--attempts",
                            "2",
                            "--max-workers",
                            "2",
                            "--retry-base-delay",
                            "0",
                        ]
                    )
            finally:
                os.environ["PATH"] = old_path

            self.assertEqual(code, 1)
            self.assertIn("manifest.json", stderr.getvalue())
            self.assertIn(verify_attestations.SLSA_PROVENANCE_PREDICATE, stderr.getvalue())
            self.assertIn("digest mismatch for manifest.json", stderr.getvalue())
            self.assertIn("after 2 attempt(s)", stderr.getvalue())

    def test_invalid_inputs_fail_closed_with_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            missing_dir = tmp_path / "missing"
            empty_dir = tmp_path / "empty"
            empty_dir.mkdir()
            no_archive_dir = tmp_path / "no-archives"
            no_archive_dir.mkdir()
            (no_archive_dir / "manifest.json").write_text("{}", encoding="utf-8")
            subdir_case = tmp_path / "with-subdir"
            subdir_case.mkdir()
            (subdir_case / "a.tar.gz").write_text("x", encoding="utf-8")
            (subdir_case / "nested").mkdir()

            for bad_dir in (missing_dir, empty_dir, no_archive_dir, subdir_case):
                with self.subTest(bad_dir=bad_dir.name):
                    with self.assertRaises(verify_attestations.VerificationConfigError):
                        verify_attestations.collect_verification_checks(bad_dir)

            valid_dir = tmp_path / "valid"
            valid_dir.mkdir()
            (valid_dir / "a.tar.gz").write_text("x", encoding="utf-8")

            for kwargs in (
                {"attempts": 0},
                {"max_workers": 0},
                {"max_workers": verify_attestations.MAX_WORKERS_LIMIT + 1},
                {"retry_base_delay": -1.0},
            ):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(verify_attestations.VerificationConfigError):
                        verify_attestations.verify_attestations(
                            asset_dir=valid_dir,
                            repo=REPO,
                            cert_identity=CERT_IDENTITY,
                            signer_digest=SIGNER_DIGEST,
                            source_digest=SOURCE_DIGEST,
                            source_ref=SOURCE_REF,
                            **kwargs,
                        )

    def test_missing_gh_executable_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            asset_dir = Path(tmp) / "release-assets"
            asset_dir.mkdir()
            (asset_dir / "Redis-8.0.2-linux-glibc2.28-x64.tar.gz").write_text(
                "x", encoding="utf-8"
            )

            def missing_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                raise FileNotFoundError("gh not found")

            results = verify_attestations.verify_attestations(
                asset_dir=asset_dir,
                repo=REPO,
                cert_identity=CERT_IDENTITY,
                signer_digest=SIGNER_DIGEST,
                source_digest=SOURCE_DIGEST,
                source_ref=SOURCE_REF,
                attempts=2,
                max_workers=2,
                retry_base_delay=0.0,
                runner=missing_runner,
            )

            self.assertEqual(len(results), 2)
            self.assertTrue(all(not r.ok and r.returncode == 127 for r in results))
            self.assertTrue(all("gh not found" in r.stderr for r in results))


if __name__ == "__main__":
    unittest.main()

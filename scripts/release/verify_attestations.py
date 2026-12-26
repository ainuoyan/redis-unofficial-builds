#!/usr/bin/env python3
"""Verify release asset attestations with bounded concurrency and fail-closed retries."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable, Sequence


SLSA_PROVENANCE_PREDICATE = "https://slsa.dev/provenance/v1"
SPDX_SBOM_PREDICATE = "https://spdx.dev/Document/v2.3"
ARCHIVE_SUFFIXES = (".tar.gz", ".zip")
DEFAULT_MAX_WORKERS = 6
MAX_WORKERS_LIMIT = 12
DEFAULT_ATTEMPTS = 3
DEFAULT_RETRY_BASE_DELAY = 2.0


class VerificationConfigError(ValueError):
    """Raised when attestation verification inputs or asset directories are invalid."""


@dataclass(frozen=True)
class VerificationCheck:
    """Single asset + predicate verification unit."""

    asset: Path
    predicate_type: str


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of verifying one asset + predicate check."""

    check: VerificationCheck
    ok: bool
    attempts: int
    returncode: int
    stderr: str = ""


RunnerFn = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
SleepFn = Callable[[float], None]


def is_archive_asset(path: Path) -> bool:
    name = path.name
    return any(name.endswith(suffix) for suffix in ARCHIVE_SUFFIXES)


def collect_verification_checks(asset_dir: Path) -> list[VerificationCheck]:
    """Collect SLSA provenance checks for all assets and SPDX SBOM checks for archives."""
    if not asset_dir.is_dir():
        raise VerificationConfigError(f"Asset directory does not exist: {asset_dir}")

    entries = sorted(asset_dir.iterdir(), key=lambda item: item.name)
    if not entries:
        raise VerificationConfigError(f"Asset directory is empty: {asset_dir}")

    assets: list[Path] = []
    for entry in entries:
        if entry.is_symlink() or not entry.is_file():
            raise VerificationConfigError(
                f"Asset directory contains non-regular entry: {entry}"
            )
        assets.append(entry)

    archives = [asset for asset in assets if is_archive_asset(asset)]
    if not archives:
        raise VerificationConfigError(
            f"Asset directory contains no release archives (*.tar.gz, *.zip): {asset_dir}"
        )

    checks = [
        VerificationCheck(asset=asset, predicate_type=SLSA_PROVENANCE_PREDICATE)
        for asset in assets
    ]
    checks.extend(
        VerificationCheck(asset=archive, predicate_type=SPDX_SBOM_PREDICATE)
        for archive in archives
    )
    return checks


def build_verify_command(
    *,
    asset: Path,
    repo: str,
    cert_identity: str,
    signer_digest: str,
    source_digest: str,
    source_ref: str,
    predicate_type: str,
    gh_executable: str = "gh",
) -> list[str]:
    """Build the exact fail-closed `gh attestation verify` command."""
    return [
        gh_executable,
        "attestation",
        "verify",
        str(asset),
        "--repo",
        repo,
        "--cert-identity",
        cert_identity,
        "--signer-digest",
        signer_digest,
        "--source-digest",
        source_digest,
        "--source-ref",
        source_ref,
        "--predicate-type",
        predicate_type,
        "--deny-self-hosted-runners",
    ]


def _default_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def verify_single_check(
    check: VerificationCheck,
    *,
    repo: str,
    cert_identity: str,
    signer_digest: str,
    source_digest: str,
    source_ref: str,
    attempts: int,
    retry_base_delay: float,
    gh_executable: str = "gh",
    runner: RunnerFn = _default_runner,
    sleep_fn: SleepFn = time.sleep,
) -> VerificationResult:
    """Run one `gh attestation verify` check with linear backoff retries."""
    cmd = build_verify_command(
        asset=check.asset,
        repo=repo,
        cert_identity=cert_identity,
        signer_digest=signer_digest,
        source_digest=source_digest,
        source_ref=source_ref,
        predicate_type=check.predicate_type,
        gh_executable=gh_executable,
    )
    last_returncode = 1
    last_stderr = ""

    for attempt in range(1, attempts + 1):
        try:
            completed = runner(cmd)
        except OSError as exc:
            last_returncode = 127
            last_stderr = str(exc)
        else:
            last_returncode = completed.returncode
            last_stderr = (completed.stderr or "").strip()
            if completed.returncode == 0:
                return VerificationResult(
                    check=check,
                    ok=True,
                    attempts=attempt,
                    returncode=0,
                )

        if attempt < attempts and retry_base_delay > 0:
            sleep_fn(attempt * retry_base_delay)

    return VerificationResult(
        check=check,
        ok=False,
        attempts=attempts,
        returncode=last_returncode,
        stderr=last_stderr,
    )


def verify_attestations(
    *,
    asset_dir: Path,
    repo: str,
    cert_identity: str,
    signer_digest: str,
    source_digest: str,
    source_ref: str,
    attempts: int = DEFAULT_ATTEMPTS,
    max_workers: int = DEFAULT_MAX_WORKERS,
    retry_base_delay: float = DEFAULT_RETRY_BASE_DELAY,
    gh_executable: str = "gh",
    runner: RunnerFn = _default_runner,
    sleep_fn: SleepFn = time.sleep,
) -> list[VerificationResult]:
    """Verify all asset provenance and archive SBOM attestations with bounded concurrency."""
    if attempts < 1:
        raise VerificationConfigError("--attempts must be at least 1")
    if max_workers < 1 or max_workers > MAX_WORKERS_LIMIT:
        raise VerificationConfigError(
            f"--max-workers must be between 1 and {MAX_WORKERS_LIMIT}"
        )
    if retry_base_delay < 0:
        raise VerificationConfigError("--retry-base-delay must be non-negative")

    checks = collect_verification_checks(asset_dir)
    worker_count = min(max_workers, len(checks))

    def _run(check: VerificationCheck) -> VerificationResult:
        return verify_single_check(
            check,
            repo=repo,
            cert_identity=cert_identity,
            signer_digest=signer_digest,
            source_digest=source_digest,
            source_ref=source_ref,
            attempts=attempts,
            retry_base_delay=retry_base_delay,
            gh_executable=gh_executable,
            runner=runner,
            sleep_fn=sleep_fn,
        )

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [executor.submit(_run, check) for check in checks]
        return [future.result() for future in futures]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", type=Path, required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--cert-identity", required=True)
    parser.add_argument("--signer-digest", required=True)
    parser.add_argument("--source-digest", required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument(
        "--deny-self-hosted-runners",
        action="store_true",
        help="Explicitly declare self-hosted runner denial (always enforced).",
    )
    parser.add_argument("--attempts", type=int, default=DEFAULT_ATTEMPTS)
    parser.add_argument("--max-workers", type=int, default=DEFAULT_MAX_WORKERS)
    parser.add_argument(
        "--retry-base-delay",
        type=float,
        default=DEFAULT_RETRY_BASE_DELAY,
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        results = verify_attestations(
            asset_dir=args.asset_dir,
            repo=args.repo,
            cert_identity=args.cert_identity,
            signer_digest=args.signer_digest,
            source_digest=args.source_digest,
            source_ref=args.source_ref,
            attempts=args.attempts,
            max_workers=args.max_workers,
            retry_base_delay=args.retry_base_delay,
        )
    except VerificationConfigError as exc:
        print(f"attestation verification configuration error: {exc}", file=sys.stderr)
        return 2

    failures = [result for result in results if not result.ok]
    if failures:
        for failure in failures:
            detail = f": {failure.stderr}" if failure.stderr else ""
            print(
                f"Required attestation verification failed for {failure.check.asset} "
                f"({failure.check.predicate_type}) after {failure.attempts} attempt(s) "
                f"(exit {failure.returncode}){detail}",
                file=sys.stderr,
            )
        return 1

    provenance_count = sum(
        1
        for result in results
        if result.check.predicate_type == SLSA_PROVENANCE_PREDICATE
    )
    sbom_count = sum(
        1 for result in results if result.check.predicate_type == SPDX_SBOM_PREDICATE
    )
    print(
        f"Verified {len(results)} attestations "
        f"({provenance_count} provenance, {sbom_count} SBOM) in {args.asset_dir} "
        f"with max_workers={args.max_workers}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

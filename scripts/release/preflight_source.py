#!/usr/bin/env python3
"""Check reviewed test patches before scheduling platform builds.

Only validates/extracts the checksum-bound archive and applies test patches in
an ephemeral tree. No upstream build scripts or binaries are executed.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/experimental"))
sys.path.insert(0, str(ROOT / "packaging/linux/patches"))
from portable_contract import ContractError, validate_source_archive
from apply_upstream_test_fixes import FixError, apply_upstream_test_fixes


def preflight(archive: Path, digest: str, version: str) -> str:
    validate_source_archive(archive, digest, version)
    with tempfile.TemporaryDirectory(prefix="redis-preflight-") as temp:
        subprocess.run(
            ["tar", "--no-same-owner", "--no-same-permissions", "-xzf",
             str(archive.resolve()), "-C", temp],
            check=True, timeout=120,
        )
        source = Path(temp) / f"redis-{version}"
        result = apply_upstream_test_fixes(version, source)
        print(f"Source compatibility verified for Redis {version}: {result}")
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        preflight(args.archive, args.sha256, args.version)
    except (ContractError, FixError, OSError, subprocess.SubprocessError) as exc:
        print(f"Redis {args.version} source preflight failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

# Release source preflight

The prepare job verifies the official source archive SHA-256 and archive paths,
then checks reviewed test patches in an ephemeral tree before scheduling either
platform build path. It does not execute upstream build scripts. Patch failures
name the Redis version and patch requiring review. Platform builds recheck their
own checksum-bound source; the preflight's modified tree is never published.

Maintenance releases after 8.2.11, 8.4.8, 8.6.8, 8.8.5 and 8.10.4 reuse their
series' reviewed patch baseline only when all forward or reverse hunks match.
The build metadata fix ID identifies the baseline patch, while the Redis version
continues to identify the actual source release. Older versions retain their
existing routing. A changed upstream test or partially incorporated patch stops
preflight and requires review; it is not silently ignored. Future-version tests
use synthetic fixtures and are not evidence of unreleased upstream compatibility.

Timing fixes remain specific to demonstrated races. The 8.2 baseline waits for
replication to reconnect with a bounded timeout, allows accumulation during that
wait, and verifies the counter stops afterward. Latency tests retain their lower
bounds and bounded scheduling headroom. No global no-latency or test skipping is
introduced.

The 8.8.5 baseline keeps all HOTKEYS sampling ratios and assertions, increasing
the workload where the expected sample count was small. It also extends the
server-side observation window beyond the one-second BLPOP deadline. The BLPOP
command timeout itself stays at one second.

The 8.10.4 baseline repeats more commands in its HOTKEYS transaction test to
exercise CPU accounting above microsecond granularity. The lazy-free test
waits for both counters because the worker updates them separately.

Rocky builds retain the digest-pinned image, refresh repository metadata and use
three network retries. DNF's existing `--nobest` option can select a complete
compatible compiler/runtime set during mirror skew; required packages must still
resolve. RPM repositories are still live, not immutable snapshots. This reduces
transient failures but does not claim bit-for-bit dependency reproducibility.

Completion still requires all nine platform jobs, both service-script jobs and
full candidate validation. Preflight success alone never approves publication.

from __future__ import annotations

import os
import re
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = ROOT / ".github/workflows/build-all-platforms.yml"
EXPERIMENTAL_WORKFLOW_PATH = ROOT / ".github/workflows/build-experimental.yml"
LINUX_BUILD_SCRIPT_PATH = ROOT / "scripts/linux/build-redis.sh"
LINUX_UPDATE_SCRIPT_PATH = ROOT / "packaging/linux/scripts/update.sh"
REVIEWED_NODE24_ACTIONS = {
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/upload-artifact": "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
    "actions/download-artifact": "3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c",
}


class WorkflowSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.experimental_workflow = EXPERIMENTAL_WORKFLOW_PATH.read_text(
            encoding="utf-8"
        )
        cls.linux_build_script = LINUX_BUILD_SCRIPT_PATH.read_text(
            encoding="utf-8"
        )
        cls.linux_update_script = LINUX_UPDATE_SCRIPT_PATH.read_text(
            encoding="utf-8"
        )

    def test_all_actions_are_pinned_to_commit_shas(self) -> None:
        workflow_paths = sorted((ROOT / ".github/workflows").glob("*.yml"))
        self.assertGreaterEqual(len(workflow_paths), 3)
        for workflow_path in workflow_paths:
            workflow = workflow_path.read_text(encoding="utf-8")
            actions = re.findall(r"^\s*uses:\s*([^\s#]+)", workflow, re.MULTILINE)
            self.assertTrue(actions, workflow_path.name)
            for action in actions:
                if action.startswith("./"):
                    self.assertIn(
                        action,
                        {
                            "./.github/workflows/build-experimental.yml",
                            "./.github/workflows/build-all-platforms.yml",
                        },
                        f"unreviewed local reusable workflow in {workflow_path.name}",
                    )
                    continue
                self.assertRegex(
                    action,
                    r"^[^@]+@[0-9a-f]{40}$",
                    f"unpinned action in {workflow_path.name}",
                )

    def test_workflow_heredoc_delimiters_are_at_shell_column_zero(self) -> None:
        for workflow_path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            workflow = workflow_path.read_text(encoding="utf-8")
            delimiters = re.findall(r"^( *)(PY|EOF)$", workflow, re.MULTILINE)
            for indentation, delimiter in delimiters:
                self.assertEqual(
                    len(indentation),
                    10,
                    f"{delimiter} is not at shell column zero in {workflow_path.name}",
                )

    def test_core_actions_use_reviewed_node24_releases(self) -> None:
        found: set[str] = set()
        for workflow_path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            workflow = workflow_path.read_text(encoding="utf-8")
            for action, revision in re.findall(
                r"^\s*uses:\s*([^@\s#]+)@([0-9a-f]{40})", workflow, re.MULTILINE
            ):
                if action not in REVIEWED_NODE24_ACTIONS:
                    continue
                found.add(action)
                self.assertEqual(
                    revision,
                    REVIEWED_NODE24_ACTIONS[action],
                    f"unreviewed {action} revision in {workflow_path.name}",
                )
        self.assertEqual(found, set(REVIEWED_NODE24_ACTIONS))

    def test_release_requires_protected_default_branch_and_environment(self) -> None:
        self.assertIn("github.ref_protected == true", self.workflow)
        self.assertIn("github.event.repository.default_branch", self.workflow)
        self.assertIn("environment:\n      name: release", self.workflow)
        self.assertIn("artifact-metadata: write", self.workflow)
        self.assertIn("id-token: write", self.workflow)
        self.assertIn("attestations: write", self.workflow)
        self.assertIn(
            "needs: [prepare, build, service_test, platform_build]", self.workflow
        )
        self.assertIn("needs: [prepare, release_acceptance]", self.workflow)
        self.assertIn("uses: ./.github/workflows/build-experimental.yml", self.workflow)
        self.assertIn("release_contract: true", self.workflow)
        self.assertNotIn("github.event_name == 'workflow_call'", self.experimental_workflow)

    def test_release_policy_and_graphql_fail_closed_are_wired(self) -> None:
        self.assertIn("validate_publish_policy.py", self.workflow)
        self.assertIn("validate_configs.py", self.workflow)
        self.assertIn("if (NF == 5)", self.workflow)
        self.assertIn("Malformed official checksum record", self.workflow)
        self.assertGreaterEqual(
            self.workflow.count("((.errors // []) | length) == 0"), 2
        )
        self.assertIn("Existing Redis Release is incomplete", self.workflow)
        self.assertIn("existing-release-assets/manifest.json", self.workflow)
        self.assertIn('"$tag_revision" != "$release_revision"', self.workflow)
        self.assertIn(
            "A compatible draft Release will be verified and resumed",
            self.workflow,
        )
        self.assertIn("A draft Release can only be resumed", self.workflow)
        self.assertNotIn("gh release delete", self.workflow)
        self.assertNotIn('case "${{ matrix.', self.workflow)
        self.assertNotIn("v=${{ needs.prepare.outputs.version }}", self.workflow)
        self.assertNotIn("gh release view", self.workflow)

    def test_direct_build_uses_an_immutable_hashes_snapshot(self) -> None:
        self.assertIn("commits/${hashes_ref}", self.workflow)
        self.assertIn("contents/${hashes_path}?ref=${hashes_commit}", self.workflow)
        self.assertIn("hashes_commit: ${{ steps.resolve.outputs.hashes_commit }}", self.workflow)
        self.assertIn("PROVIDED_HASHES_COMMIT: ${{ inputs.hashes_commit }}", self.workflow)
        self.assertIn('if [[ -n "${PROVIDED_HASHES_COMMIT:-}" ]]', self.workflow)
        self.assertIn("REDIS_HASHES_COMMIT", self.workflow)
        self.assertIn("[0-9]{0,5}", self.workflow)

    def test_windows_lifecycle_calls_check_exit_codes(self) -> None:
        self.assertIn('Test-LifecycleInvocation.ps1', self.experimental_workflow)
        self.assertIn('function Invoke-RedisLifecycleScript', self.experimental_workflow)
        self.assertIn('throw "$Name-Redis.ps1 failed with exit code $LASTEXITCODE."',
                      self.experimental_workflow)
        self.assertNotRegex(self.experimental_workflow,
                            r"& \(Join-Path \$scripts '(?:Install|Update|Uninstall)-Redis.ps1'\)")

    def test_only_explicit_build_only_force_rebuild_bypasses_old_assets(self) -> None:
        prepare = self.workflow.split("          release_exists=false\n", 1)[1]
        bypass, existing = prepare.split("          elif jq -e", 1)
        condition = re.search(
            r"^          if (\[\[ .* \]\]); then$", bypass, re.MULTILINE
        )
        self.assertIsNotNone(condition)
        self.assertIn("existing-release-assets/manifest.json", existing)
        self.assertIn(' --packaging-root "$GITHUB_WORKSPACE"', existing)
        for force in (None, "false", "true", "invalid"):
            for publish in (None, "false", "true", "invalid"):
                with self.subTest(force=force, publish=publish):
                    env = os.environ.copy()
                    for name, value in (
                        ("FORCE_REBUILD", force), ("PUBLISH_RELEASE", publish)
                    ):
                        env.pop(name, None)
                        if value is not None:
                            env[name] = value
                    result = subprocess.run(
                        ["bash", "-c", f"{condition.group(1)}"],
                        env=env, check=False,
                    )
                    self.assertEqual(
                        result.returncode == 0,
                        force == "true" and publish in (None, "false"),
                    )

    def test_linux_build_has_time_for_one_complete_serial_test_retry(self) -> None:
        build_job = self.workflow.split("\n  build:\n", 1)[1].split(
            "\n  service_test:\n", 1
        )[0]
        self.assertIn("timeout-minutes: 90", build_job)
        self.assertIn("./runtest --clients 1 --timeout 1200", self.linux_build_script)
        self.assertIn(
            'bash "$PROJECT_ROOT/scripts/run-test-with-one-retry.sh"',
            self.linux_build_script,
        )

    def test_rocky_build_uses_python_311_for_asset_validation(self) -> None:
        build_job = self.workflow.split("\n  build:\n", 1)[1].split(
            "\n  service_test:\n", 1
        )[0]
        self.assertIn("            python3.11 \\\n", build_job)
        self.assertIn(
            "          python3.11 scripts/release/validate_release_asset.py",
            build_job,
        )
        self.assertNotIn(
            "          python3 scripts/release/validate_release_asset.py",
            build_job,
        )

    def test_release_is_a_verified_resumable_draft_published_once(self) -> None:
        self.assertIn("before-create.json", self.workflow)
        self.assertIn("pre-publish-state.json", self.workflow)
        self.assertIn("Draft Release changed during verification", self.workflow)
        self.assertIn("expected-asset-content.json", self.workflow)
        self.assertIn("draft-asset-records.json", self.workflow)
        self.assertIn("pre-publish-asset-records.json", self.workflow)
        self.assertIn("published-asset-records.json", self.workflow)
        self.assertIn("sha256:${asset_sha256}", self.workflow)
        self.assertIn("{id, name, size, digest}", self.workflow)
        self.assertGreaterEqual(
            self.workflow.count("fetch_release_asset_records"), 4
        )
        self.assertIn("release == null and .data.repository.ref == null", self.workflow)
        self.assertIn("gh release create", self.workflow)
        self.assertIn("--draft", self.workflow)
        self.assertIn(
            "Reusing an existing verified draft after an interrupted publication",
            self.workflow,
        )
        self.assertIn(".data.repository.ref == null or", self.workflow)
        self.assertNotIn('"repos/${GITHUB_REPOSITORY}/git/refs"', self.workflow)
        self.assertNotIn("create-tag-response.json", self.workflow)
        self.assertIn("pre-publish-release.json", self.workflow)
        self.assertIn(".target_commitish == $revision", self.workflow)
        self.assertIn("gh release download", self.workflow)
        self.assertIn("release_metadata.py validate", self.workflow)
        self.assertIn('gh api --method PATCH', self.workflow)
        self.assertIn('"repos/${GITHUB_REPOSITORY}/releases/${draft_id}"', self.workflow)
        self.assertIn("-F draft=false", self.workflow)
        self.assertIn("-f make_latest=false", self.workflow)
        self.assertIn("publish-response.json", self.workflow)
        self.assertIn("published-readback-assets", self.workflow)
        self.assertNotIn("gh release edit", self.workflow)
        self.assertIn("published_assets", self.workflow)
        self.assertIn(".data.repository.ref.target.oid == $revision", self.workflow)
        self.assertNotIn("gh release upload", self.workflow)
        self.assertNotIn("--clobber", self.workflow)
        self.assertNotIn("gh release delete", self.workflow)
        self.assertNotIn("--method DELETE", self.workflow)

    def test_release_identity_contains_only_redis_and_version(self) -> None:
        self.assertIn('release_tag="Redis-${version}"', self.workflow)
        self.assertIn('release_tag="${release_tag}-r${release_revision}"', self.workflow)
        self.assertIn('release_tag="$RELEASE_TAG"', self.workflow)
        self.assertIn("REQUESTED_RELEASE_REVISION", self.workflow)
        self.assertIn("release_tag: ${{ steps.resolve.outputs.release_tag }}", self.workflow)
        self.assertIn('gh release create "$release_tag"', self.workflow)
        self.assertIn('--title "Redis ${REDIS_VERSION}"', self.workflow)
        self.assertNotIn(
            '--title "Redis ${REDIS_VERSION} unofficial builds"',
            self.workflow,
        )
        self.assertNotIn(
            '--title "Redis ${REDIS_VERSION} experimental builds"',
            self.workflow,
        )
        self.assertGreaterEqual(
            self.workflow.count('gh release download "$release_tag"'),
            3,
        )

    def test_release_metadata_and_attestations_are_current(self) -> None:
        verifier_script = (
            ROOT / "scripts/release/verify_attestations.py"
        ).read_text(encoding="utf-8")
        self.assertIn("manifest.json", self.workflow)
        self.assertIn("SHA256SUMS", self.workflow)
        self.assertIn(".spdx.json", self.workflow)
        pinned_attest = (
            "actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6"
        )
        self.assertEqual(self.workflow.count(pinned_attest), 2)
        self.assertIn("sbom-path:", self.workflow)
        self.assertEqual(
            self.workflow.count("python3 scripts/release/verify_attestations.py"), 4
        )
        self.assertIn("https://slsa.dev/provenance/v1", self.workflow)
        self.assertIn("https://spdx.dev/Document/v2.3", self.workflow)
        self.assertIn("https://slsa.dev/provenance/v1", verifier_script)
        self.assertIn("https://spdx.dev/Document/v2.3", verifier_script)
        self.assertIn('"attestation"', verifier_script)
        self.assertIn('"verify"', verifier_script)
        for flag in (
            "--repo",
            "--cert-identity",
            "--signer-digest",
            "--source-digest",
            "--source-ref",
            "--predicate-type",
            "--deny-self-hosted-runners",
        ):
            self.assertIn(flag, verifier_script)
        self.assertIn("--cert-identity", self.workflow)
        self.assertIn("--signer-digest", self.workflow)
        self.assertIn("--source-digest", self.workflow)
        self.assertIn("--source-ref", self.workflow)
        self.assertIn("--deny-self-hosted-runners", self.workflow)
        self.assertIn("full_release_metadata.py", self.workflow)
        self.assertIn("--asset-dir existing-release-assets", self.workflow)
        self.assertIn("--asset-dir release-assets", self.workflow)
        self.assertIn("--asset-dir published-assets", self.workflow)
        self.assertIn("--asset-dir published-readback-assets", self.workflow)
        self.assertIn("release_acceptance:", self.workflow)
        self.assertIn("Create and validate exact 21-asset candidate", self.workflow)
        self.assertIn("full-release-candidate", self.workflow)
        self.assertIn("Download verified full-platform candidate", self.workflow)

        prepare_section = self.workflow.split("\n  prepare:\n", 1)[1].split(
            "\n  build:\n", 1
        )[0]
        step7_section = self.workflow.split(
            "- name: Verify uploaded attestations before publication\n", 1
        )[1].split("- name: Prepare release notes\n", 1)[0]
        step9_section = self.workflow.split(
            "- name: Create verified draft and publish once\n", 1
        )[1]

        for section_name, section, expected_attempts, expected_calls in (
            ("prepare", prepare_section, "--attempts 3", 1),
            ("release step 7", step7_section, "--attempts 6", 1),
            ("release step 9", step9_section, "--attempts 3", 2),
        ):
            with self.subTest(section=section_name):
                self.assertEqual(
                    section.count("python3 scripts/release/verify_attestations.py"),
                    expected_calls,
                )
                self.assertEqual(section.count(expected_attempts), expected_calls)
                for flag in (
                    "--cert-identity",
                    "--signer-digest",
                    "--source-digest",
                    "--source-ref",
                    "--deny-self-hosted-runners",
                ):
                    self.assertEqual(section.count(flag), expected_calls)

    def test_release_notes_include_both_attestation_verification_commands(self) -> None:
        notes = self.workflow.split("- name: Prepare release notes", 1)[1].split(
            "- name: Create verified draft and publish once", 1
        )[0]
        self.assertEqual(notes.count("gh attestation verify"), 2)
        self.assertIn("https://slsa.dev/provenance/v1", notes)
        self.assertIn("https://spdx.dev/Document/v2.3", notes)
        self.assertIn("--repo ${GITHUB_REPOSITORY}", notes)
        self.assertEqual(notes.count("--deny-self-hosted-runners"), 2)

    def test_release_notes_describe_the_full_platform_contract(self) -> None:
        notes = self.workflow.split("- name: Prepare release notes", 1)[1].split(
            "- name: Create verified draft and publish once", 1
        )[0]
        self.assertIn("exactly 21 assets", notes)
        self.assertIn("精确包含 21 个资产", notes)
        self.assertIn("Linux glibc 2.17 legacy", notes)
        self.assertIn("Linux musl 1.2", notes)
        self.assertIn("macOS 15+", notes)
        self.assertIn("Windows x64", notes)
        self.assertNotIn("${PACKAGE_VARIANT}", notes)

    def test_upstream_build_is_unprivileged_with_read_only_packaging(self) -> None:
        self.assertIn("Create unprivileged builder", self.workflow)
        self.assertIn("/opt/redis-packaging", self.workflow)
        self.assertIn("chmod -R go-w", self.workflow)
        self.assertIn("setpriv", self.workflow)
        self.assertIn("--no-new-privs", self.workflow)
        self.assertIn("env -i", self.workflow)

    def test_experimental_linux_builds_resolve_numeric_setpriv_ids(self) -> None:
        workflow = self.experimental_workflow
        self.assertEqual(
            workflow.count('builder_uid="$(id -u redis-builder)"'), 2
        )
        self.assertEqual(
            workflow.count('builder_gid="$(id -g redis-builder)"'), 2
        )
        self.assertEqual(workflow.count('--reuid "$builder_uid"'), 2)
        self.assertEqual(workflow.count('--regid "$builder_gid"'), 2)
        self.assertNotIn("--reuid redis-builder", workflow)
        self.assertNotIn("--regid redis-builder", workflow)

    def test_musl_tests_use_procps_process_detection(self) -> None:
        musl_job = self.experimental_workflow.split("  musl:\n", 1)[1].split(
            "\n  macos:\n", 1
        )[0]
        self.assertIn("make musl-dev procps python3", musl_job)

    def test_portable_update_rollback_uses_a_startup_failure(self) -> None:
        musl_job = self.experimental_workflow.split("  musl:\n", 1)[1].split(
            "\n  macos:\n", 1
        )[0]
        macos_job = self.experimental_workflow.split("  macos:\n", 1)[1].split(
            "\n  windows:\n", 1
        )[0]
        self.assertIn(
            "docker run --rm \\\n"
            "            --env REDIS_VERSION \\\n"
            '            --volume "$archive:/tmp/redis-package.tar.gz:ro"',
            musl_job,
        )
        for job in (musl_job, macos_job):
            self.assertIn('candidate_server="$package/bin/redis-server"', job)
            self.assertIn('saved_candidate="$stage/redis-server.acceptance"', job)
            self.assertIn('if [ "\\${1:-}" = "--version" ]; then', job)
            self.assertIn("exit 73", job)
            self.assertIn("update_failed=false", job)
            self.assertNotIn("mock-bin", job)
            self.assertNotIn("install-failure-injected", job)

    def test_glibc217_build_preserves_only_the_pinned_manylinux_toolchain(self) -> None:
        glibc_job = self.experimental_workflow.split("  glibc217:\n", 1)[1].split(
            "\n  musl:\n", 1
        )[0]
        self.assertIn(
            'toolchain_root="/opt/rh/devtoolset-10/root"', glibc_job
        )
        self.assertIn('[[ -x "$toolchain_root/usr/bin/cc"', glibc_job)
        self.assertIn(
            'PATH="$toolchain_root/usr/bin:/usr/local/sbin:', glibc_job
        )
        self.assertIn(
            'LD_LIBRARY_PATH="$toolchain_root/usr/lib64:', glibc_job
        )
        self.assertNotIn('PATH="$PATH"', glibc_job)
        self.assertNotIn('LD_LIBRARY_PATH="$LD_LIBRARY_PATH"', glibc_job)

    def test_build_info_records_only_installed_rpm_dependencies(self) -> None:
        dependency_report = self.linux_build_script.split(
            '    echo "Selected build dependency packages:"\n', 1
        )[1].split("  fi\n", 1)[0]
        self.assertIn("for dependency_package in", dependency_report)
        self.assertIn(
            'if rpm -q "$dependency_package" >/dev/null 2>&1; then',
            dependency_report,
        )
        self.assertIn("gcc-c++", dependency_report)
        self.assertIn("devtoolset-10-gcc", dependency_report)
        self.assertNotIn("python3", dependency_report)

    def test_stable_linux_build_installs_cpp_compiler(self) -> None:
        dependency_step = self.workflow.split(
            "      - name: Install build dependencies\n", 1
        )[1].split("\n      - name: Checkout packaging project\n", 1)[0]
        self.assertIn("gcc-c++", dependency_step)

    def test_service_gate_covers_local_socket_expiry_and_quoted_paths(self) -> None:
        self.assertIn("Fresh installation unexpectedly exposed TCP", self.workflow)
        self.assertIn("bind 127.0.0.1", self.workflow)
        self.assertIn("redis-unofficial-expiry-test", self.workflow)
        self.assertIn('dir \"/usr/local/redis/custom data-数据\"', self.workflow)
        self.assertIn("redis.sock", self.workflow)

        install_step = self.workflow.split(
            "      - name: Test installation and service\n", 1
        )[1].split("\n      - name: Test update and data preservation", 1)[0]
        custom_dir_config = install_step.index(
            "'s|^dir /usr/local/redis/data$|dir "
        )
        persisted_data = install_step.index(
            "redis_cli SET redis-unofficial-service-test preserved"
        )
        self.assertLess(custom_dir_config, persisted_data)
        self.assertNotIn(
            '/usr/local/redis/data/dump.rdb "$custom_data_dir/dump.rdb"',
            install_step,
        )
        self.assertIn(
            'sudo test -f "$custom_data_dir/dump.rdb"', install_step
        )
        update_step = self.workflow.split(
            "      - name: Test update and data preservation\n", 1
        )[1].split("\n      - name: Test failed-update rollback", 1)[0]
        self.assertIn(
            "sudo test -f '/usr/local/redis/custom data-数据/dump.rdb'",
            update_step,
        )
        self.assertIn(
            "Service was not active after the update.", self.workflow
        )
        self.assertIn(
            "Redis data was not preserved by the update.", self.workflow
        )

        rollback_step = self.workflow.split(
            "      - name: Test failed-update rollback\n", 1
        )[1].split("\n      - name: Test uninstall, reinstall, and purge", 1)[0]
        self.assertIn(
            "sudo test -f '/usr/local/redis/custom data-数据/dump.rdb'",
            rollback_step,
        )
        uninstall_step = self.workflow.split(
            "      - name: Test uninstall, reinstall, and purge\n", 1
        )[1].split("\n\n  release:", 1)[0]
        self.assertIn(
            "sudo test -f /usr/local/redis/conf/redis.conf", uninstall_step
        )
        self.assertIn(
            "sudo test -f '/usr/local/redis/custom data-数据/dump.rdb'",
            uninstall_step,
        )

    def test_failed_update_resets_systemd_failure_before_restart(self) -> None:
        rollback = self.linux_update_script.split(
            "rollback_update() {", 1
        )[1].split("\ntrap 'rollback_update $?' ERR", 1)[0]
        reset_failed = rollback.index(
            'systemctl reset-failed "$REDIS_SERVICE_NAME"'
        )
        restart = rollback.index('systemctl start "$REDIS_SERVICE_NAME"')
        self.assertLess(reset_failed, restart)


if __name__ == "__main__":
    unittest.main()

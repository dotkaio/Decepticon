"""Exercise installer configuration checksums with local files and the real Bash verifier."""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
CONFIG_FILES = ("docker-compose.yml", "config/litellm.yaml", ".env.example")


class InstallerConfigIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="decepticon-installer-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.install_dir = self.directory / "install"
        self.install_dir.mkdir()
        self.manifest_path = self.directory / "release-checksums.txt"
        self.checksums: dict[str, str] = {}
        for name in CONFIG_FILES:
            target = self.install_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"fixture for {name}\n")
            self.checksums[name] = hashlib.sha256(target.read_bytes()).hexdigest()
        # Load the shipped functions without running the installer entry point.
        self.installer = (REPO_ROOT / "scripts/install.sh").read_text().rsplit('\nmain "$@"', 1)[0]
        self.manifest = "".join(f"{digest}  {name}\n" for name, digest in self.checksums.items())

    def _verify(
        self, manifest: str, *, skip_verify: bool = False
    ) -> subprocess.CompletedProcess[str]:
        self.manifest_path.write_text(manifest)
        environment = os.environ.copy()
        environment.update(
            INSTALLER_TEST_DIRECTORY=str(self.install_dir),
            INSTALLER_TEST_MANIFEST=str(self.manifest_path),
            DECEPTICON_SKIP_VERIFY="1" if skip_verify else "0",
        )
        # Only replace the network transport. Hashing, parsing, and file checks are real.
        script = (
            self.installer
            + r"""
DECEPTICON_VERSION=1.2.3
curl() {
    while [[ "$#" -gt 0 ]]; do
        if [[ "$1" == "-o" ]]; then
            cp "$INSTALLER_TEST_MANIFEST" "$2"
            return
        fi
        shift
    done
    return 2
}
verify_config_manifest "$INSTALLER_TEST_DIRECTORY"
"""
        )
        return subprocess.run(
            ["bash"],
            input=script,
            capture_output=True,
            text=True,
            env=environment,
            timeout=10,
            check=False,
        )

    def _assert_rejected(self, manifest: str, message: str, *, skip_verify: bool = False) -> None:
        completed = self._verify(manifest, skip_verify=skip_verify)
        self.assertNotEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn(message, completed.stderr)

    def test_accepts_release_sha256sum_manifest(self) -> None:
        completed = self._verify(self.manifest)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_accepts_binary_mode_checksum_markers(self) -> None:
        completed = self._verify(self.manifest.replace("  ", " *"))
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_accepts_uppercase_hex_digests(self) -> None:
        manifest = "".join(f"{digest.upper()}  {name}\n" for name, digest in self.checksums.items())
        completed = self._verify(manifest)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_accepts_blank_lines_and_trailing_whitespace(self) -> None:
        manifest = "\n" + "".join(f"  {line} \t\n\n" for line in self.manifest.splitlines())
        completed = self._verify(manifest)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_accepts_manifest_without_final_newline(self) -> None:
        completed = self._verify(self.manifest.rstrip("\n"))
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_rejects_modified_config_bytes(self) -> None:
        (self.install_dir / "docker-compose.yml").write_text("changed fixture\n")
        self._assert_rejected(self.manifest, "Checksum mismatch for docker-compose.yml")

    def test_rejects_mismatch_on_unterminated_final_line(self) -> None:
        (self.install_dir / ".env.example").write_text("changed fixture\n")
        self._assert_rejected(self.manifest.rstrip("\n"), "Checksum mismatch for .env.example")

    def test_rejects_empty_manifest(self) -> None:
        self._assert_rejected("", "missing checksum")

    def test_rejects_each_missing_required_entry(self) -> None:
        for missing in CONFIG_FILES:
            with self.subTest(missing=missing):
                manifest = "".join(
                    f"{digest}  {name}\n"
                    for name, digest in self.checksums.items()
                    if name != missing
                )
                self._assert_rejected(manifest, f"missing checksum for {missing}")

    def test_rejects_duplicate_required_entry(self) -> None:
        self._assert_rejected(
            self.manifest + self.manifest.splitlines()[0] + "\n",
            "duplicate checksum for docker-compose.yml",
        )

    def test_rejects_non_sha256_digest(self) -> None:
        manifest = self.manifest.replace(self.checksums["docker-compose.yml"], "not-a-digest")
        self._assert_rejected(manifest, "Malformed checksum manifest entry")

    def test_rejects_missing_path(self) -> None:
        self._assert_rejected(self.manifest + "0" * 64 + "\n", "Malformed checksum manifest entry")

    def test_rejects_extra_manifest_column(self) -> None:
        manifest = self.manifest.replace("docker-compose.yml", "docker-compose.yml extra")
        self._assert_rejected(manifest, "Malformed checksum manifest entry")

    def test_rejects_paths_outside_required_configs(self) -> None:
        manifest = self.manifest + "0" * 64 + "  ../outside\n"
        self._assert_rejected(manifest, "unexpected path ../outside")

    def test_rejects_missing_config_file(self) -> None:
        (self.install_dir / "config/litellm.yaml").unlink()
        self._assert_rejected(
            self.manifest, "Manifest lists config/litellm.yaml but the file is missing"
        )

    def test_skip_verify_does_not_accept_incomplete_downloaded_manifest(self) -> None:
        self._assert_rejected("", "missing checksum", skip_verify=True)


if __name__ == "__main__":
    unittest.main()

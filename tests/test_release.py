"""Regression checks for the release artifact and publishing boundaries."""

import contextlib
import io
import re
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from scripts.verify_dist import SDIST_REQUIRED, WHEEL_REQUIRED, verify_sdist, verify_wheel


ROOT = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    def test_test_workflow_uses_a_read_only_token(self):
        workflow = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"(?m)^permissions:\n  contents: read\n\S")
        self.assertNotRegex(workflow, r"(?m)^\s*[\w-]+: (?:write|write-all)\s*$")

    def test_maturin_excludes_local_install_metadata(self):
        with (ROOT / "pyproject.toml").open("rb") as manifest:
            excluded = tomllib.load(manifest)["tool"]["maturin"]["exclude"]
        self.assertIn(".ai-standard-install.json", excluded)

    def test_release_build_tools_match_the_package(self):
        with (ROOT / "pyproject.toml").open("rb") as manifest:
            (requirement,) = tomllib.load(manifest)["build-system"]["requires"]
        self.assertRegex(requirement, r"^maturin==\d+\.\d+\.\d+$")
        for name in ("tests", "publish"):
            workflow = (ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
            installs = re.findall(r"pip install '([^']*maturin[^']*)'", workflow)
            self.assertEqual(installs, [requirement, requirement])
        release = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
        self.assertIn(f"maturin-version: v{requirement.split('==')[1]}", release)
        self.assertRegex(release, r"RELEASE_RUST: '\d+\.\d+\.\d+'")
        self.assertEqual(release.count("toolchain: ${{ env.RELEASE_RUST }}"), 3)

    def test_wheel_verifier_requires_async_driver(self):
        with tempfile.TemporaryDirectory() as temp:
            wheel = Path(temp) / "zodish-1.0-cp314-abi3-any.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                for name in WHEEL_REQUIRED - {"zodish/_async.py"}:
                    archive.writestr(name, b"")
                archive.writestr("zodish/_native.abi3.so", b"")
            with self.assertRaisesRegex(SystemExit, r"missing: zodish/_async\.py"):
                verify_wheel(wheel)

    def test_wheel_verifier_rejects_cached_bytecode(self):
        with tempfile.TemporaryDirectory() as temp:
            wheel = Path(temp) / "zodish-1.0-cp314-abi3-any.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                for name in WHEEL_REQUIRED:
                    archive.writestr(name, b"")
                archive.writestr("zodish/_native.abi3.so", b"")
                archive.writestr("zodish/__pycache__/_core.cpython-314.pyc", b"")
            with self.assertRaisesRegex(SystemExit, "local build output"):
                verify_wheel(wheel)

    def test_sdist_verifier_checks_sources_and_local_install_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            sdist = Path(temp) / "zodish-1.0.tar.gz"
            for change in (
                None,
                ".ai-standard-install.json",
                "dist/old.whl",
                "dist/old.tar.gz",
                "src/zodish/_async.py",
                "src/zodish/_encoding.py",
                "src/zodish/_dataclass_codec.py",
                "scripts/verify_dist.py",
                ".github/workflows/publish.yml",
                "rust/schema/evaluate/dataclass.rs",
                "rust/session/containers/dataclass.rs",
            ):
                with self.subTest(change=change):
                    files = dict.fromkeys(SDIST_REQUIRED, b"")
                    files["pyproject.toml"] = b'[project]\nversion = "1.0"\n'
                    files["Cargo.toml"] = b'[package]\nversion = "1.0"\n'
                    if change in (".ai-standard-install.json", "dist/old.whl", "dist/old.tar.gz"):
                        files[change] = b"{}"
                    elif change:
                        del files[change]
                    with tarfile.open(sdist, "w:gz") as archive:
                        for name, data in files.items():
                            member = tarfile.TarInfo(f"zodish-1.0/{name}")
                            member.size = len(data)
                            archive.addfile(member, io.BytesIO(data))
                    if change:
                        with self.assertRaisesRegex(SystemExit, re.escape(change)):
                            verify_sdist(sdist)
                    else:
                        with contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(verify_sdist(sdist), "1.0")

    def test_release_builds_and_verifies_the_same_commit(self):
        workflow = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
        jobs = dict(
            re.findall(
                r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)",
                workflow.split("\njobs:\n", 1)[1],
                re.M | re.S,
            )
        )
        resolve = jobs["verify-version"]
        self.assertIn("github.sha", resolve)
        self.assertIn("format('refs/tags/{0}', inputs.tag)", resolve)
        self.assertIn("git rev-parse HEAD", resolve)
        self.assertIn('"$commit" != "$GITHUB_SHA"', resolve)
        for name in (
            "build-sdist",
            "build-wheels",
            "build-free-threaded-wheels",
            "verify-artifacts",
        ):
            with self.subTest(job=name):
                self.assertEqual(
                    re.findall(r"^\s+ref: (.+)$", jobs[name], re.M),
                    ["${{ needs.verify-version.outputs.commit }}"],
                )
        verify = jobs["verify-artifacts"]
        self.assertNotIn("id-token:", verify)
        self.assertIn("attestations: read", verify)
        self.assertIn("VERIFIED_COMMIT: ${{ needs.verify-version.outputs.commit }}", verify)
        self.assertIn("for artifact in dist/*", verify)
        self.assertIn(
            '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/publish.yml"', verify,
        )
        self.assertIn('--source-digest "$VERIFIED_COMMIT"', verify)
        self.assertIn("--deny-self-hosted-runners", verify)
        self.assertLess(verify.index("gh attestation verify"), verify.index("upload-artifact@"))
        self.assertLess(
            verify.index("python scripts/verify_dist.py"), verify.index("upload-artifact@")
        )
        self.assertIn("steps.verified.outputs.artifact-id", verify)

    def test_publisher_only_downloads_verified_artifact_and_publishes(self):
        workflow = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
        publish = workflow.split("\n  publish:\n", 1)[1]
        self.assertIn("needs: verify-artifacts", publish)
        self.assertIn("if: needs.verify-artifacts.outputs.artifact-id != ''", publish)
        self.assertIn("environment: pypi", publish)
        self.assertIn("id-token: write", publish)
        self.assertIn("artifact-ids: ${{ needs.verify-artifacts.outputs.artifact-id }}", publish)
        self.assertEqual(
            re.findall(r"^\s+(?:- )?uses: ([^@]+)@[0-9a-f]{40}", publish, re.M),
            ["actions/download-artifact", "pypa/gh-action-pypi-publish"],
        )
        self.assertNotRegex(publish, r"(?m)^\s+(?:- )?run:")

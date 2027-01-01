"""Regression checks for the release artifact and publishing boundaries."""

import base64
import contextlib
import csv
import hashlib
import io
import re
import tarfile
import tempfile
import tomllib
import unittest
import warnings
import zipfile
from pathlib import Path

from scripts.verify_dist import (
    SDIST_REQUIRED,
    WHEEL_REQUIRED,
    main,
    verify_sdist,
    verify_wheel,
)


ROOT = Path(__file__).resolve().parents[1]


def _record_hash(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _write_test_wheel(
    path: Path,
    *,
    omit: frozenset[str] = frozenset(),
    extra: dict[str, bytes] | None = None,
    native_data: bytes = b"native-extension",
    wheel_tag: str | None = None,
    metadata_version: str | None = None,
    requirements: str = "Requires-Python: >=3.14",
    bad_record_hash_for: str | None = None,
    omit_from_record: str | None = None,
    duplicate_entry: str | None = None,
    symlink_entry: str | None = None,
    version: str = "1.0",
) -> None:
    files = {name: f"# {name}\n".encode() for name in WHEEL_REQUIRED - omit}
    files["zodish/_native.abi3.so"] = native_data
    parts = path.stem.split("-")
    tag = wheel_tag or "-".join(parts[-3:])
    dist_info = f"zodish-{version}.dist-info"
    files[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: zodish\nVersion: {metadata_version or version}\n"
        f"{requirements}\n"
    ).encode()
    files[f"{dist_info}/WHEEL"] = (
        f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n"
    ).encode()
    if extra:
        files.update(extra)

    record_rows = []
    for name, data in files.items():
        if name == omit_from_record:
            continue
        digest = "bad-hash" if name == bad_record_hash_for else _record_hash(data)
        record_rows.append((name, digest, str(len(data))))
    record_rows.append((f"{dist_info}/RECORD", "", ""))
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(record_rows)

    with warnings.catch_warnings(), zipfile.ZipFile(path, "w") as archive:
        warnings.simplefilter("ignore", UserWarning)
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr(f"{dist_info}/RECORD", buffer.getvalue())
        if duplicate_entry is not None:
            archive.writestr(duplicate_entry, b"duplicate")
        if symlink_entry is not None:
            info = zipfile.ZipInfo(symlink_entry)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "_core.py")


def _write_test_sdist(
    path: Path,
    *,
    omit: frozenset[str] = frozenset(),
    extra_files: dict[str, bytes] | None = None,
    extra_members: tuple[tarfile.TarInfo, ...] = (),
    version: str = "1.0",
) -> None:
    files = dict.fromkeys(SDIST_REQUIRED - omit, b"")
    files["pyproject.toml"] = b'[project]\nname = "zodish"\nversion = "1.0"\n'
    files["Cargo.toml"] = b'[package]\nname = "zodish-core"\nversion = "1.0"\n'
    if extra_files:
        files.update(extra_files)
    root = f"zodish-{version}"
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(f"{root}/{name}")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        for member in extra_members:
            if member.size:
                archive.addfile(member, io.BytesIO(b"x" * member.size))
            else:
                archive.addfile(member)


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
        tests_workflow = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r"pip install '([^']*maturin[^']*)'", tests_workflow),
            [requirement, requirement],
        )
        release = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r"pip install '([^']*maturin[^']*)'", release),
            [requirement] * 3,
        )
        self.assertIn(f"maturin-version: v{requirement.split('==')[1]}", release)
        self.assertRegex(release, r"RELEASE_RUST: '\d+\.\d+\.\d+'")
        self.assertEqual(release.count("toolchain: ${{ env.RELEASE_RUST }}"), 4)

    def test_wheel_verifier_requires_async_driver(self):
        with tempfile.TemporaryDirectory() as temp:
            wheel = Path(temp) / "zodish-1.0-cp314-abi3-any.whl"
            _write_test_wheel(wheel, omit=frozenset({"zodish/_async.py"}))
            with self.assertRaisesRegex(SystemExit, r"missing: zodish/_async\.py"):
                verify_wheel(wheel)

    def test_wheel_verifier_rejects_cached_bytecode(self):
        with tempfile.TemporaryDirectory() as temp:
            wheel = Path(temp) / "zodish-1.0-cp314-abi3-any.whl"
            _write_test_wheel(
                wheel,
                extra={"zodish/__pycache__/_core.cpython-314.pyc": b""},
            )
            with self.assertRaisesRegex(SystemExit, "local build output"):
                verify_wheel(wheel)

    def test_wheel_verifier_checks_integrity_metadata_and_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            wheel = Path(temp) / "zodish-1.0-cp314-abi3-any.whl"
            _write_test_wheel(wheel)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(verify_wheel(wheel), "1.0")

            cases = (
                ({"bad_record_hash_for": "zodish/_core.py"}, "RECORD hash/size mismatch"),
                ({"omit_from_record": "zodish/_core.py"}, "RECORD coverage mismatch"),
                ({"extra": {"evil.pth": b"payload"}}, "unexpected entry: evil\\.pth"),
                ({"metadata_version": "9.9"}, "METADATA Version"),
                ({"requirements": "Requires-Python: >=3.15"}, "Requires-Python"),
                (
                    {"requirements": "Requires-Python: >=3.14\nRequires-Dist: example"},
                    "runtime dependencies",
                ),
                ({"wheel_tag": "cp315-abi3-macosx_11_0_arm64"}, "WHEEL Tags do not include"),
                ({"native_data": b""}, "empty native extension"),
                ({"duplicate_entry": "zodish/_core.py"}, "duplicate entries"),
                ({"extra": {"../escape.py": b"x"}}, "unsafe path"),
                ({"symlink_entry": "zodish/link.py"}, "symlink entry"),
            )
            for kwargs, pattern in cases:
                with self.subTest(pattern=pattern):
                    _write_test_wheel(wheel, **kwargs)
                    with self.assertRaisesRegex(SystemExit, pattern):
                        verify_wheel(wheel)

            old_abi3 = Path(temp) / "zodish-1.0-cp311-abi3-any.whl"
            _write_test_wheel(old_abi3, wheel_tag="cp311-abi3-any")
            with self.assertRaisesRegex(SystemExit, "not tagged"):
                verify_wheel(old_abi3)

    def test_bundled_gcc_runtime_is_specific_to_musllinux(self):
        with tempfile.TemporaryDirectory() as temp:
            bundled = {"zodish.libs/libgcc_s-f685abf1.so.1": b"runtime"}
            wheel = Path(temp) / "zodish-1.0-cp314-abi3-musllinux_1_2_x86_64.whl"
            _write_test_wheel(wheel, extra=bundled)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(verify_wheel(wheel), "1.0")
            other = Path(temp) / "zodish-1.0-cp314-abi3-win_amd64.whl"
            _write_test_wheel(other, extra=bundled)
            with self.assertRaisesRegex(SystemExit, "unexpected entry"):
                verify_wheel(other)

    def test_manylinux_filename_expands_to_individual_platform_tags(self):
        with tempfile.TemporaryDirectory() as temp:
            platforms = "manylinux2014_x86_64.manylinux_2_17_x86_64"
            wheel = Path(temp) / f"zodish-1.0-cp314-abi3-{platforms}.whl"
            tags = [f"cp314-abi3-{platform}" for platform in platforms.split(".")]
            _write_test_wheel(wheel, wheel_tag="\nTag: ".join(tags))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(verify_wheel(wheel), "1.0")
            _write_test_wheel(wheel, wheel_tag=tags[0])
            with self.assertRaisesRegex(SystemExit, "WHEEL Tags do not include"):
                verify_wheel(wheel)
            _write_test_wheel(wheel, wheel_tag="\nTag: ".join([*tags, "cp314-abi3-win_amd64"]))
            with self.assertRaisesRegex(SystemExit, "unexpected tags"):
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
                    omit: frozenset[str] = frozenset()
                    extra_files: dict[str, bytes] | None = None
                    if change in (
                        ".ai-standard-install.json",
                        "dist/old.whl",
                        "dist/old.tar.gz",
                    ):
                        extra_files = {change: b"{}"}
                    elif change:
                        omit = frozenset({change})
                    _write_test_sdist(sdist, omit=omit, extra_files=extra_files)
                    if change:
                        with self.assertRaisesRegex(SystemExit, re.escape(change)):
                            verify_sdist(sdist)
                    else:
                        with contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(verify_sdist(sdist), "1.0")

    def test_sdist_verifier_rejects_unsafe_and_non_regular_members(self):
        with tempfile.TemporaryDirectory() as temp:
            sdist = Path(temp) / "zodish-1.0.tar.gz"
            duplicate = tarfile.TarInfo("zodish-1.0/README.md")
            _write_test_sdist(sdist, extra_members=(duplicate,))
            with self.assertRaisesRegex(SystemExit, "duplicate members"):
                verify_sdist(sdist)
            link = tarfile.TarInfo("zodish-1.0/linked")
            link.type = tarfile.SYMTYPE
            link.linkname = "pyproject.toml"
            hardlink = tarfile.TarInfo("zodish-1.0/hard")
            hardlink.type = tarfile.LNKTYPE
            hardlink.linkname = "pyproject.toml"
            traversal = tarfile.TarInfo("zodish-1.0/../outside")
            traversal.size = 1
            for member in (link, hardlink, traversal):
                with self.subTest(member=member.name, type=member.type):
                    _write_test_sdist(sdist, extra_members=(member,))
                    with self.assertRaisesRegex(SystemExit, re.escape(member.name.split("/")[-1])):
                        verify_sdist(sdist)

    def test_main_enforces_expected_count_single_sdist_and_clean_dist(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            wheel = dist / "zodish-1.0-cp314-abi3-any.whl"
            sdist = dist / "zodish-1.0.tar.gz"
            _write_test_wheel(wheel)
            _write_test_sdist(sdist)
            with contextlib.redirect_stdout(io.StringIO()):
                args = [str(dist), "--expect-wheels", "1", "--expect-version"]
                self.assertEqual(main([*args, "1.0"]), 0)
                with self.assertRaisesRegex(SystemExit, "expected version"):
                    main([*args, "1.1"])
            with self.assertRaisesRegex(SystemExit, "expected 2 wheels"):
                main([str(dist), "--expect-wheels", "2"])

            stray = dist / "notes.txt"
            stray.write_text("stray")
            with self.assertRaisesRegex(SystemExit, "stray files"):
                main([str(dist)])
            stray.unlink()

            extra_sdist = dist / "zodish-copy.tar.gz"
            extra_sdist.write_bytes(sdist.read_bytes())
            with self.assertRaisesRegex(SystemExit, "exactly one sdist"):
                main([str(dist)])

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
        for name in (
            "build-sdist",
            "build-wheels",
            "build-free-threaded-wheels",
        ):
            with self.subTest(upload_job=name):
                self.assertIn("if-no-files-found: error", jobs[name])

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
        self.assertIn("python scripts/verify_dist.py dist --expect-wheels 17", verify)
        self.assertIn('--expect-version "${RELEASE_TAG#v}"', verify)
        self.assertIn("Verify release wheel matrix", verify)
        self.assertIn("Smoke-test the Linux x86_64 abi3 wheel and sdist", verify)
        self.assertLess(verify.index("gh attestation verify"), verify.index("upload-artifact@"))
        self.assertLess(
            verify.index("python scripts/verify_dist.py"), verify.index("upload-artifact@")
        )
        self.assertLess(
            verify.index("gh attestation verify"),
            verify.index("Smoke-test the Linux x86_64 abi3 wheel and sdist"),
        )
        self.assertLess(
            verify.index("Smoke-test the Linux x86_64 abi3 wheel and sdist"),
            verify.index("upload-artifact@"),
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


if __name__ == "__main__":
    unittest.main()

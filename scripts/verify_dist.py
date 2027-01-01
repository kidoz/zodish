"""Verify the contents of the built wheel and source distribution."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import re
import stat
import sys
import tarfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath


WHEEL_REQUIRED = {
    "zodish/__init__.py",
    "zodish/_annotations.py",
    "zodish/_async.py",
    "zodish/_boundary.py",
    "zodish/_codecs.py",
    "zodish/_core.py",
    "zodish/_dataclass_codec.py",
    "zodish/_encoding.py",
    "zodish/_errors.py",
    "zodish/_json_schema.py",
    "zodish/_validated_dataclasses.py",
    "zodish/_validate_call.py",
    "zodish/schemas.py",
    "zodish/_native.pyi",
    "zodish/py.typed",
}
SDIST_REQUIRED = {
    "build.rs",
    "pyproject.toml",
    "Cargo.toml",
    "Cargo.lock",
    "README.md",
    "SECURITY.md",
    "docs/how-to/handle-untrusted-input.md",
    "LICENSE",
    "rust/lib.rs",
    "rust/errors.rs",
    "rust/runtime.rs",
    "rust/schema.rs",
    "rust/schema/checks.rs",
    "rust/schema/evaluate.rs",
    "rust/schema/evaluate/containers.rs",
    "rust/schema/evaluate/dataclass.rs",
    "rust/schema/json.rs",
    "rust/schema/kind.rs",
    "rust/session.rs",
    "rust/session/callbacks.rs",
    "rust/session/composition.rs",
    "rust/session/containers.rs",
    "rust/session/containers/dataclass.rs",
    "rust/session/containers/object.rs",
    "rust/session/containers/record.rs",
    "rust/session/containers/sequence.rs",
    "rust/session/dispatch.rs",
    "rust/session/evaluate.rs",
    "rust/session/gc.rs",
    "rust/session/wrappers.rs",
    "rust/stack.rs",
    "rust/values.rs",
    *(f"src/{name}" for name in WHEEL_REQUIRED),
    "tests/test_schemas.py",
    "tests/test_async.py",
    "tests/test_async_codecs.py",
    "tests/test_codecs.py",
    "tests/test_json_schema.py",
    "tests/test_properties.py",
    "tests/test_json_limits.py",
    "examples/codec_migration.py",
    "tests/test_validated_dataclasses.py",
    "tests/test_release.py",
    "scripts/verify_dist.py",
    ".github/workflows/publish.yml",
    "tests/test_native.py",
    "examples/quickstart.py",
    "examples/typing_checks.py",
    "examples/verify_native.py",
    "benchmarks/bench_parse.py",
    ".github/workflows/tests.yml",
}


def _all(dist: Path, pattern: str) -> list[Path]:
    matches = sorted(dist.glob(pattern))
    if not matches:
        raise SystemExit(f"expected at least one {pattern} in {dist}")
    return matches


def _require(names: set[str], required: set[str], artifact: Path) -> None:
    missing = sorted(required - names)
    if missing:
        raise SystemExit(f"{artifact.name} is missing: {', '.join(missing)}")


def _reject_build_outputs(names: set[str], artifact: Path) -> None:
    for name in sorted(names):
        entry = PurePosixPath(name)
        if "__pycache__" in entry.parts or name.endswith((".pyc", ".pyo", ".whl", ".tar.gz")):
            raise SystemExit(f"{artifact.name} contains a local build output: {name}")


def _reject_unsafe_name(name: str, artifact: Path) -> None:
    path = PurePosixPath(name)
    if (
        not name
        or "\\" in name
        or path.is_absolute()
        or ".." in path.parts
        or (path.parts and ":" in path.parts[0])
    ):
        raise SystemExit(f"{artifact.name} contains an unsafe path: {name}")


def _sha256_digest(data: bytes) -> str:
    encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + encoded.decode("ascii")


def _wheel_version(wheel: Path) -> str:
    parts = wheel.name.split("-")
    if len(parts) < 5 or parts[0] != "zodish":
        raise SystemExit(f"invalid wheel filename: {wheel.name}")
    return parts[1]


def _verify_wheel_tag(wheel: Path) -> None:
    parts = wheel.stem.split("-")
    if len(parts) >= 5 and "abi3" in parts:
        python_tag, abi_tag = parts[-3], parts[-2]
        if (
            abi_tag == "abi3"
            and python_tag.startswith("cp")
            and python_tag[2:].isdigit()
            and int(python_tag[2:]) >= 314
        ):
            return
    elif len(parts) >= 5:
        python_tag, abi_tag = parts[-3], parts[-2]
        if (
            python_tag.startswith("cp")
            and python_tag[2:].isdigit()
            and int(python_tag[2:]) >= 314
            and abi_tag == f"{python_tag}t"
        ):
            return
    raise SystemExit(
        f"{wheel.name} is not tagged with the stable or free-threaded ABI"
    )


def verify_wheel(wheel: Path) -> str:
    with zipfile.ZipFile(wheel) as archive:
        infos = archive.infolist()
        names_list = [info.filename for info in infos]
        names = set(names_list)
        if len(names_list) != len(names):
            raise SystemExit(f"{wheel.name} contains duplicate entries")
        for info in infos:
            _reject_unsafe_name(info.filename, wheel)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise SystemExit(f"{wheel.name} contains a symlink entry: {info.filename}")
        _reject_build_outputs(names, wheel)
        _require(names, WHEEL_REQUIRED, wheel)
        natives = {
            name
            for name in names
            if name.startswith("zodish/_native.") and name.endswith((".so", ".pyd"))
        }
        if len(natives) != 1:
            raise SystemExit(
                f"{wheel.name} must contain exactly one native extension, found {sorted(natives)}"
            )
        native_name = next(iter(natives))
        if archive.getinfo(native_name).file_size == 0:
            raise SystemExit(f"{wheel.name} has an empty native extension: {native_name}")

        file_names = {name for name in names if not name.endswith("/")}
        dist_info_dirs = {
            PurePosixPath(name).parts[0]
            for name in file_names
            if PurePosixPath(name).parts[0].endswith(".dist-info")
        }
        if len(dist_info_dirs) != 1:
            raise SystemExit(f"{wheel.name} must contain one dist-info directory")
        dist_info = next(iter(dist_info_dirs))
        metadata_name = f"{dist_info}/METADATA"
        wheel_meta_name = f"{dist_info}/WHEEL"
        record_name = f"{dist_info}/RECORD"
        _require(
            file_names,
            {metadata_name, wheel_meta_name, record_name},
            wheel,
        )
        # Maturin bundles the GCC runtime alongside the extension on musl.
        musl = wheel.stem.split("-")[-1].startswith("musllinux_")
        for name in file_names:
            if musl and re.fullmatch(r"zodish\.libs/libgcc_s-[0-9a-f]{8}\.so\.1", name):
                continue
            if not (name.startswith("zodish/") or name.startswith(f"{dist_info}/")):
                raise SystemExit(f"{wheel.name} contains an unexpected entry: {name}")

        version = _wheel_version(wheel)
        if dist_info != f"zodish-{version}.dist-info":
            raise SystemExit(f"{wheel.name} has an inconsistent dist-info directory")
        metadata = BytesParser().parsebytes(archive.read(metadata_name))
        if metadata.get_all("Requires-Python") != [">=3.14"]:
            raise SystemExit(f"{wheel.name} must declare Requires-Python >=3.14")
        if "Requires-Dist" in metadata:
            raise SystemExit(f"{wheel.name} has unexpected Python runtime dependencies")
        meta_name = metadata["Name"] or ""
        normalized_name = meta_name.replace("_", "-").replace(".", "-").lower()
        if normalized_name != "zodish":
            raise SystemExit(f"{wheel.name} METADATA Name is {meta_name!r}, expected 'zodish'")
        if str(metadata["Version"]) != version:
            raise SystemExit(
                f"{wheel.name} METADATA Version {metadata['Version']!r} "
                f"does not match filename version {version!r}"
            )
        wheel_meta = archive.read(wheel_meta_name).decode("utf-8")
        tags = {
            line.partition(":")[2].strip()
            for line in wheel_meta.splitlines()
            if line.startswith("Tag:")
        }
        # A manylinux filename can compress multiple platform tags with
        # dots. WHEEL records each supported platform on its own Tag line.
        python_tag, abi_tag, platforms = wheel.stem.split("-")[-3:]
        expected = {f"{python_tag}-{abi_tag}-{platform}" for platform in platforms.split(".")}
        if missing := expected - tags:
            raise SystemExit(f"{wheel.name} WHEEL Tags do not include {sorted(missing)}")
        if extra := tags - expected:
            raise SystemExit(f"{wheel.name} WHEEL has unexpected tags: {sorted(extra)}")
        if "Root-Is-Purelib: false" not in wheel_meta:
            raise SystemExit(f"{wheel.name} WHEEL must declare Root-Is-Purelib: false")

        record_rows = list(csv.reader(io.StringIO(archive.read(record_name).decode("utf-8"))))
        record: dict[str, tuple[str, str]] = {}
        for row in record_rows:
            if len(row) != 3:
                raise SystemExit(f"{wheel.name} has a malformed RECORD row: {row!r}")
            path, hash_value, size_value = row
            _reject_unsafe_name(path, wheel)
            if path in record:
                raise SystemExit(f"{wheel.name} RECORD has duplicate path: {path}")
            record[path] = (hash_value, size_value)
        if set(record) != file_names:
            unrecorded = sorted(file_names - set(record))
            missing_from_wheel = sorted(set(record) - file_names)
            raise SystemExit(
                f"{wheel.name} RECORD coverage mismatch "
                f"(unrecorded: {unrecorded}, missing from wheel: {missing_from_wheel})"
            )
        for name in sorted(file_names):
            expected_hash, expected_size = record[name]
            if name == record_name:
                if expected_hash or expected_size:
                    raise SystemExit(f"{wheel.name} RECORD entry for itself must be unhashed")
                continue
            data = archive.read(name)
            if expected_hash != _sha256_digest(data) or expected_size != str(len(data)):
                raise SystemExit(f"{wheel.name} RECORD hash/size mismatch for {name}")

    _verify_wheel_tag(wheel)
    print(f"wheel ok: {wheel.name} ({native_name})")
    return version


def verify_sdist(sdist: Path) -> str:
    with tarfile.open(sdist, "r:gz") as archive:
        members = archive.getmembers()
        if len({member.name for member in members}) != len(members):
            raise SystemExit(f"{sdist.name} contains duplicate members")
        if any(PurePosixPath(m.name).name == ".ai-standard-install.json" for m in members):
            raise SystemExit(f"{sdist.name} contains local .ai-standard-install.json metadata")
        for member in members:
            _reject_unsafe_name(member.name, sdist)
            if not (member.isfile() or member.isdir()):
                raise SystemExit(
                    f"{sdist.name} contains a non-regular member: {member.name}"
                )
        names = {member.name for member in members if member.isfile()}
        _reject_build_outputs(names, sdist)
        pyprojects = sorted(
            name
            for name in names
            if PurePosixPath(name).name == "pyproject.toml" and len(PurePosixPath(name).parts) == 2
        )
        if len(pyprojects) != 1:
            raise SystemExit(f"{sdist.name} must contain one top-level pyproject.toml")
        root = PurePosixPath(pyprojects[0]).parent
        _require(names, {str(root / name) for name in SDIST_REQUIRED}, sdist)
        for name in names:
            if PurePosixPath(name).parts[0] != root.name:
                raise SystemExit(f"{sdist.name} contains an entry outside {root.name}: {name}")
        pyproject_file = archive.extractfile(str(root / "pyproject.toml"))
        cargo_file = archive.extractfile(str(root / "Cargo.toml"))
        if pyproject_file is None or cargo_file is None:
            raise SystemExit(f"{sdist.name} is missing build metadata")
        pyproject = tomllib.loads(pyproject_file.read().decode())
        cargo = tomllib.loads(cargo_file.read().decode())

    python_version: str = str(pyproject["project"]["version"])
    cargo_version: str = str(cargo["package"]["version"])
    if python_version != cargo_version:
        raise SystemExit(
            f"version mismatch: pyproject {python_version}, Cargo.toml {cargo_version}"
        )
    names_match = (
        pyproject["project"].get("name") == "zodish"
        and cargo["package"].get("name") == "zodish-core"
    )
    if not names_match:
        raise SystemExit(f"{sdist.name} has unexpected project or crate package name")
    expected_root = f"zodish-{python_version}"
    if root.name != expected_root:
        raise SystemExit(f"{sdist.name} root is {root.name!r}, expected {expected_root!r}")
    if sdist.name != f"{expected_root}.tar.gz":
        raise SystemExit(f"sdist filename {sdist.name!r} does not match {expected_root!r}")
    print(f"sdist ok: {sdist.name} ({python_version})")
    return python_version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", nargs="?", default="dist", type=Path)
    parser.add_argument("--expect-wheels", type=int, default=None)
    parser.add_argument("--expect-version", help="expected package version, without v")
    args = parser.parse_args(argv)
    dist: Path = args.dist
    if not dist.is_dir():
        raise SystemExit(f"distribution directory not found: {dist}")
    wheels = _all(dist, "*.whl")
    sdists = sorted(dist.glob("*.tar.gz"))
    if len(sdists) != 1:
        raise SystemExit(f"expected exactly one sdist in {dist}, found {len(sdists)}")
    expected_wheels: int | None = args.expect_wheels
    if expected_wheels is not None and len(wheels) != expected_wheels:
        raise SystemExit(f"expected {expected_wheels} wheels in {dist}, found {len(wheels)}")
    tag_triples = {tuple(wheel.stem.split("-")[-3:]) for wheel in wheels}
    if len(tag_triples) != len(wheels):
        raise SystemExit("wheels must have unique platform/ABI tag triples")
    entries = list(dist.iterdir())
    if any(not entry.is_file() for entry in entries) or len(entries) != len(wheels) + 1:
        raise SystemExit(f"{dist} contains stray files or directories")
    wheel_versions = {verify_wheel(wheel) for wheel in wheels}
    sdist_versions = {verify_sdist(sdists[0])}
    versions = wheel_versions | sdist_versions
    if len(versions) != 1:
        raise SystemExit(
            "artifact version mismatch: "
            f"wheels {sorted(wheel_versions)}, sdists {sorted(sdist_versions)}"
        )
    if args.expect_version is not None and args.expect_version not in versions:
        raise SystemExit(f"expected version {args.expect_version}, found {sorted(versions)}")
    print(
        f"artifacts ok: {len(wheels)} wheel(s), {len(sdists)} sdist(s), "
        f"version {versions.pop()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

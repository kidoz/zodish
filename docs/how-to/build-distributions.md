# How to build and verify distributions

Use this guide when you need a release wheel or source distribution and want to
confirm their contents and the native extension.

## Build the artifacts

Release jobs use Rust 1.101.0 and maturin 1.16.0. To reproduce the compiler
selection with rustup, install that version and set `RUSTUP_TOOLCHAIN=1.101.0`.
The minimum supported Rust version for source builds remains 1.85.
When updating build tools, keep the backend pin in `pyproject.toml`, both
workflow files and the commands below in sync. Test a clean install after
each change. Start with an empty output directory for each version.

Install maturin into the environment to make its CLI available, then build a
release wheel and source distribution:

```bash
python -m pip install 'maturin==1.16.0'
maturin build --release --locked --interpreter python --out dist
maturin sdist --out dist
python scripts/verify_dist.py dist
```

Artifacts are written to `dist/`.

If `just` is installed:

```bash
just dist         # build the wheel and sdist
just dist-check   # build and verify contents
```

`just dist-check` verifies the wheel layout, ABI tag, `METADATA`/`WHEEL`/`RECORD`
consistency and hashes, non-empty native extension, sdist contents and member
safety, and version agreement. `scripts/verify_dist.py dist --expect-wheels N`
also enforces an exact wheel count, unique tag triples, one sdist, and no stray
files in the distribution directory. Use `--expect-version 1.1.0` to check
the release version independently of the files. Release CI supplies the tag
version. Wheels must declare `Requires-Python: >=3.14` and no runtime Python
dependencies. Source archives must contain unique members.

## Verify in a clean environment

Install an artifact and run the native check:

```bash
python examples/verify_native.py
```

This checks that the compiled Rust extension loads, preserves the interpreter's
GIL state, and can parse a value.

## Publish from GitHub Actions

`.github/workflows/publish.yml` publishes to PyPI when a GitHub release is
published, or when the workflow is dispatched manually.

1. Sync the `pyproject.toml` and `Cargo.toml` versions and update `CHANGELOG.md`.
2. Create and publish a GitHub release whose tag matches the version, for
   example `v1.1.0`.
3. The workflow verifies the manifest versions and release tag, builds the
   sdist, builds abi3 wheels for glibc and musllinux Linux (x86_64 and aarch64),
   macOS (x86_64 and arm64), and Windows x64, and builds and smoke-tests the
   free-threaded wheels on their native runners. It then checks artifact
   integrity (`verify_dist.py --expect-wheels 17`), the expected 7 abi3 + 10
   free-threaded platform matrix, and build provenance against the workflow and
   release commit, smoke-tests the Linux x86_64 abi3 wheel and sdist in clean
   environments, and publishes with PyPI trusted publishing.

PyPI must have a trusted publisher configured for this repository:

| Field | Value |
| --- | --- |
| Owner | `kidoz` |
| Repository | `zodish` |
| Workflow | `publish.yml` |
| Environment | `pypi` |

The publish job uses `id-token: write` and no API token. A manual dispatch
also publishes. Only retry a failed release from its existing tag, for example
`gh workflow run publish.yml --ref v1.1.0 -f tag=v1.1.0`. The workflow checks
that the [dispatch ref](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)
and the tag resolve to the same commit. PyPI may reject files already uploaded.

## Verify provenance

The local archive check validates contents and versions. In Actions, a separate
job also [verifies each GitHub attestation](https://cli.github.com/manual/gh_attestation_verify)
before storing the files for the publisher. For a downloaded release file,
set `artifact` to its path and `commit` to the independently verified full
release commit ID, then run the same check.

```bash
gh attestation verify "$artifact" \
  --repo kidoz/zodish \
  --signer-workflow kidoz/zodish/.github/workflows/publish.yml \
  --source-digest "$commit" \
  --deny-self-hosted-runners
```

Local builds have no GitHub release attestation.

## Know the artifact constraints

- GIL wheels use the CPython 3.14+ stable ABI and must match the operating
  system and architecture. An Apple Silicon macOS wheel cannot be used on Linux
  or Windows.
- Version-specific free-threaded `cp314t`/`cp315t` wheels are published for
  Linux x86_64/aarch64 glibc, macOS x86_64/arm64, and Windows x64.
- Installing a compatible prebuilt wheel does not require Rust. Building from
  source does.
- Free-threaded musllinux wheels are not published.

## Related

- [Contribute to Zodish](contribute.md)
- [Architecture](../explanation/architecture.md)

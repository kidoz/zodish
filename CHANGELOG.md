# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [1.1.0] - 2027-01-01

### Added

- JSON parsing and validation methods accept an optional keyword-only
  `max_bytes` limit. Oversized input returns a root `too_big` issue before
  decoding. The default remains unlimited.
- Type checkers infer decoded and wire values for compound tuple and union
  codecs with up to four compatible components.
- Add reproducible composition tests and a runnable example for migrating
  JSON field names while accepting legacy requests.

### Changed

- Reuse the compiled codec encoder on both synchronous and asynchronous calls.
  Model validation and wire conversion share the same object layout rules.
- Read single-name object fields directly and allocate duplicate tracking only
  when several aliases for a field are present.
- Measure codec construction and error serialization separately. The parse
  benchmark can report peak Python allocations outside the timed run.

### Security

- Check distribution versions against the release tag. Require the declared
  Python minimum and zero runtime dependencies in wheel metadata, and reject
  duplicate source archive entries.

## [1.0.3] - 2027-01-01

### Fixed

- Convert and serialize native issue branch trees iteratively and traverse all
  branches during GC collection. Deep union branch trees no longer cause native
  stack overflows on small-stack threads, permanent `RecursionError` on
  `.issues`/`str()`/`to_dict()`, or uncollected `params` reference cycles.
  Conversion of cyclic user `Issue.branches` still raises `RecursionError`.
- Run inherited model validators base-first before a subclass's own validator
  instead of silently replacing them, and normalize empty `ValidationError`
  rejections to a `custom` `Invalid value` issue in direct construction and
  `acreate`. Reject Zodish internal attribute names as model field names.
- Preserve synchronous dataclass and compound codec behavior with lazy inputs.
  Async parsing still awaits callbacks resolved by lazy fields. Standalone
  irreversible `.encode()` raises the built-in `TypeError`.
- Guard container shapes in reverse-encoding model graphs so `codecs.union` and
  dataclass `safe_encode` fall through or return `Failure` instead of raising
  callback `TypeError`/`KeyError` on wrong-shaped branch values.
- Substitute earlier type parameters inside composite generic defaults (such as
  `T | None` or `list[T]`) at runtime in `Schema[...]` subscriptions.

### Security

- Enforce canonical and unique input aliases on native `object` node construction.
- Harden `verify_dist.py` with path/member safety, `RECORD` hash and coverage
  checks, `METADATA`/`WHEEL` checks, non-empty native checks, unique tag triples,
  a single sdist check, and optional `--expect-wheels` count enforcement.
  Verify the release wheel matrix, smoke-test the Linux x86_64 abi3 wheel and
  sdist after provenance verification, and fail artifact uploads when empty.

## [1.0.2] - 2027-01-01

### Fixed

- Preserve nested wire names and optional fields when encoding dataclasses
  and plain schemas in compound codecs. Run plain field validators once per
  direction and retain enclosing paths on nested dataclass issues.
- Reject reverse encoding of constrained coercions consistently.
- Derive output JSON Schema requiredness from the first union branch that
  accepts an omitted field.
- Reflect encoded lists for sets and encoded key types for maps and keyed
  records in sync and async type hints. Existing one- and two-argument
  `Schema` annotations remain valid.

### Changed

- Exclude cached bytecode and nested distributions from release archives.
- Share reverse graph construction, object layouts and native alias handling.
  Group codec, dataclass and JSON Schema tests by topic.

### Security

- Pin the release compiler and build backend. Check each distribution's
  provenance against the release workflow and commit before publishing.
  Manual retries must run from the release commit.
- Add private reporting instructions and guidance for handling untrusted data.

## [1.0.1] - 2026-12-14

### Fixed

- Preserve bound Python argument names in `@z.validate_call` even when
  annotations contain wire aliases.
- Check required keys and member types in `TypedDict` output guards and item
  types in parameterized `frozenset` guards.
- Keep integer `multiple_of` checks exact for fractional divisors.
- Report integer conversion limits as validation failures in JSON parsing,
  JSON text codecs and ISO duration codecs.
- Include enclosing paths in model validator issues and report duplicate
  aliases consistently across sync and async typed objects.
- Match validated dataclass input JSON Schema requiredness to the constructor.
- Reject distributions missing the async driver or native dataclass sources.

### Security

- Require `serde_json` 1.0.157 or later and update the locked Serde crates
  to 1.0.230.

## [1.0.0] - 2026-11-21

### Added

- Native `codec_item` evaluation for compound codecs, so array, record/map,
  tuple, union, optional, and nullable codecs preserve per-parse context and
  relocate child issues at their item path, including across async suspension.
- `.catch(value)` accepts a constant fallback, snapshots it at schema
  construction, and returns a fresh deep copy for each failure.
- Record and map decoding reports `duplicate_key` at the normalized key and
  aggregates value issues for both colliding entries.
- `z.coerce.integer()` and `z.coerce.number()` accept trimmed ASCII decimal
  strings. Integers use an optional sign and digits; numbers also allow a
  fraction and exponent. Integer precision and the interpreter digit limit are
  preserved.
- `.email()` validates an ASCII dot-atom local part with DNS-label domains.
- `z.codecs.path()` decodes to `pathlib.PurePath` without touching the
  filesystem.
- JSON Schema tuple export omits `prefixItems` when a tuple has no fixed items.
- `@z.validate_call` infers dataclass return annotations and checks returned
  instances, including dataclasses nested in containers.
- Model validators wrapped in `staticmethod` or `classmethod` are rejected with
  `TypeError` at decoration or class assembly.
- Release artifacts are verified in a dedicated job and published only from the
  verified artifact set; the sdist requires `build.rs` and rejects local
  `.ai-standard-install.json` metadata.
- The test workflow declares `contents: read` permissions.

### Changed

- Missing input in native primitive fast paths is now rejected; required object
  fields and container items report `required` instead of treating the sentinel
  as a value.
- Intersections stop immediately on control exceptions such as
  `asyncio.CancelledError`, preserving the original exception instead of
  converting it to issues.
- Lazy schemas resolve through one shared cache; closing or resetting an async
  session releases resolved nodes, and a poisoned cache reports `RuntimeError`
  instead of panicking.
- Async evaluation matches primitive kinds explicitly, so unhandled node kinds
  fail at compile time.
- Numeric coercion uses ASCII decimal parsing instead of Python `int()`/`float()`
  fallbacks; boolean coercion uses ASCII case folding. Separators, non-ASCII
  digits, base prefixes, and non-finite results are rejected.
- String coercion and `stringbool` handle lone surrogates as validation issues
  instead of raising `UnicodeEncodeError`; `stringbool` keeps Python Unicode
  case folding.
- Error display escapes non-printable characters in human-readable paths while
  structured issue paths retain the original keys.
- Compound codec recursion uses lazy native nodes instead of Python transform
  callbacks.

### Fixed

- Compound codec issue paths from callbacks and union branches are relocated
  under their container item, including after async suspension.
- Missing values no longer pass through `unknown()` fast paths in objects,
  arrays, and tuples.
- Record key collisions aggregate even when either value is invalid.
- Empty tuple JSON Schema exports no longer emit `"prefixItems": []`.
- Lone surrogates no longer raise `UnicodeEncodeError` in coercion or
  `stringbool` evaluation.
- Validated dataclass return annotations in `@z.validate_call` no longer reject
  returned instances by re-parsing them as mappings.

### Security

- The test workflow uses a read-only token.
- The release sdist excludes local agent-install metadata and the verifier
  rejects it if present.
- Documentation adds request-body size guidance and clarifies that `.email()`,
  `.jwt()`, and `.url()` validate syntax only; applications must verify
  deliverability, signatures and claims, and destination policy.

## [0.12.0] - 2026-10-27

### Added

- Runnable examples for a JSON API boundary, environment and query strings,
  webhook events, validated dataclasses, cross-field checks, recursive trees,
  and async checks. `examples/typed_objects.py` covers which of those object
  forms a type checker can see. See `examples/README.md`.
- `z.adapter()` builds ordinary schemas from supported runtime annotations;
  `@z.validate_call` validates sync/async function arguments and return values.
- Parse APIs accept per-call `context` with six context-aware sync/async
  refinement, super-refinement, and transform builders.
- `@z.model_validator` runs one cross-field instance method after validated
  dataclass construction and native codec decoding, including async fields.
- `wire_names()` accepts multiple unique input aliases, emits the canonical name
  on encode, and reports `duplicate_key` when aliases are supplied together.

## [0.11.1] - 2026-10-23

### Fixed

- Constructing an undecorated subclass of a validated dataclass now follows the
  standard dataclass constructor without field validation. Previously the
  inherited validating `__init__` validated undecorated subclasses, contrary to
  the documented behavior.

### Changed

- Clarified that `validate()` does not accept `error=` and that `z.enum`
  mismatches report `invalid_value`.

## [0.11.0] - 2026-10-23

### Added

- Validated dataclasses support `InitVar` construction and `init=False` fields:
  InitVar values are validated and passed to `__post_init__` without being
  stored or encoded; defaulted `init=False` fields are validated and assigned
  before post-init. Codec decode accepts InitVar input and applies `init=False`
  defaults; encode omits both. Inherited InitVar/`init=False` fields work.
- `@z.dataclass(validate_assignment=True)` validates and normalizes later
  assignments to declared stored fields, including post-init and no-default
  `init=False` assignments. Invalid assignments raise `ValidationError` with
  field-prefixed paths and leave the previous value unchanged. The option is
  inherited by decorated subclasses, requires a non-frozen dataclass, and
  leaves construction-only behavior unchanged by default.
- `@z.dataclass(async_fields=True)` permits async construction schemas and adds
  `await Model.acreate(...)` for decoded-value construction. Direct construction
  raises when async schemas are present; synchronous defaults, inherited async
  fields, class-level async parsing, and async annotation guards are supported.
  Async construction cannot be combined with `validate_assignment=True`.
- `z.create_model()` creates keyword-only validated dataclasses from runtime
  field-schema mappings or a plain strip `z.object` shape. It supports explicit
  and inferred defaults, mutable-default copying, codecs, classmethods, JSON
  Schema, frozen/slots, and assignment validation; dynamic field types are
  statically `Any`.
- Validated dataclasses expose class-level `parse`, safe/async, JSON, `encode`,
  and `to_json_schema` methods backed by a cached `z.codecs.dataclass` schema.
  `z.ValidatedModel` provides typed classmethods; decorated classes also receive
  them at runtime unless a user-defined method or field name wins.
- Validated dataclasses support generic classes and parameterized dataclass
  bases. Unbound class type parameters validate as `Any`; decorated
  parameterized subclasses substitute concrete type arguments into inherited
  fields and codecs. Variadic generic parameters remain unsupported.
- Self-referential validated dataclasses support direct construction with
  nested instances and codec `parse`/`encode` with nested encoded dictionaries,
  including `Node | None`, `list[Node]`, frozen/slots, assignment validation,
  deferred annotations, containing classes, generic recursion, recursive JSON
  Schema export with `$ref` definitions, and async field codecs through
  `parse_async`/`encode_async`.
- Validated dataclasses support one or more dataclass bases (ordinary or
  validated), including diamond inheritance, plus non-dataclass mixins, field
  overrides/additions, inherited defaults/factories, `__post_init__`,
  frozen/slots, and codec decoding. Standard dataclass MRO field-order and
  duplicate-field rules apply. Generic bases and undecorated subclasses remain
  unsupported.
- `@z.dataclass` validates direct dataclass construction, including defaults
  and default factories, and exposes typed constructors through
  `dataclass_transform`. Decoration-time checks reject unsupported dataclass
  features and incompatible explicit field schemas; explicit outputs receive a
  native type guard.
- `z.codecs.dataclass` recognizes validated classes and decodes them without
  re-entering the validating constructor, validating omitted defaults once and
  applying annotation guards to explicit `fields=` outputs. Ordinary dataclass
  codecs keep their existing behavior.

### Fixed

- Numeric multiple checks preserve integral float precision and bound fractional
  roundoff tolerance, rejecting large nonmultiples and nonzero values near zero.
- Generic validated dataclass inheritance no longer creates cyclic type-parameter
  bindings, and `ClassVar` declarations are excluded from constructor fields.
- Built-in string formats reject trailing newlines while custom `.regex()`
  retains Python `re.search` semantics. Base64url codecs accept valid unpadded
  input, matching their input schemas.
- Typed objects and branded containers retain their reversible encoders. Wired
  dataclass codec fields round-trip through their encoded names in both sync and
  async modes, while direct construction uses Python attribute names.
- JSON fast paths fall back to Python decoding for lone surrogates in input or
  schema literals instead of raising `UnicodeEncodeError`.
- Pinned `psm` to preserve Rust 1.85 source builds and added an MSRV CI check.
- Native validation rejects cyclic `Issue.branches` graphs with
  `RecursionError` instead of overflowing the Rust stack.
- Native validation checks the remaining thread stack during evaluation, so
  recursive schemas and callbacks that re-enter `parse` raise `RecursionError`
  on small-stack threads instead of crashing the interpreter.
- Issues and object, typed-object, and discriminated-union schemas are now
  hashable. Issue hashing uses code, message, path, and branches; metadata
  remains excluded from schema equality and hashing.
- Native async sessions close and release references when a resume raises,
  instead of remaining stuck in a running state.
- `ValidationError` now carries a message in `args`, and validation errors and
  issues can be pickled and deep-copied.

### Changed

- Codec collection and composition combinators (`z.codecs.array`,
  `.record()`, `z.codecs.union`, and `z.codecs.tuple`) now start with empty
  metadata, matching the plain collection constructors. Wrapper combinators
  still preserve metadata.
- Split the JSON Schema exporter, codec layer, error/result types, and schema
  core into private modules; the public `zodish.schemas` surface is unchanged.
- Synchronous and asynchronous evaluators now share `super_refine`,
  `string_bool`, and discriminated-union interpretation logic, preventing
  semantic drift between parse modes.
- Added a single Rust kind registry covering operation names, arity, and
  async/primitive/JSON-fast capability flags; schema-kind bookkeeping no longer
  duplicates those tables.
- Documented and type-checked the Python shapes consumed by the native
  evaluator (`_node`, `Issue` fields, `ValidationError.issues`/`_from_bundle`,
  and raw issue tuples) in `zodish/_boundary.py`.
- Documented `.regex()` backtracking risk, nested-union worst-case cost, and
  GIL-holding behavior for long synchronous parses.
- Release workflows pin third-party actions to commit SHAs, attest build
  provenance for wheels and sdists, and require an explicit tag for manual
  publishes. Benchmark result snapshots are excluded from the sdist, and the
  benchmark lock records artifact hashes.
- Validated dataclass codecs now decode and encode through native
  `dataclass_decode`/`dataclass_encode` nodes: one native evaluation per
  instance covers field validation, defaults and factories, annotation guards,
  InitVar routing, `init=False` fields, wire names, frozen/slots assembly, and
  `__post_init__`, with identical issue contents. Synchronous, asynchronous,
  and recursive validated classes all use the native nodes; plain dataclass
  codecs are unchanged and no public API changed. Paired single-machine
  measurements show codec decode/encode roughly 50% faster
  (`benchmarks/results/2026-10-23-macos-arm64-native-dataclass-codec.md`).

## [0.10.0] - 2026-10-22

### Added

- CI enforces a `deny.toml` dependency policy with `cargo deny`: security
  advisories, yanked releases, allowed licenses, duplicate crate versions,
  wildcard requirements, and registry sources are checked. Run the same check
  locally with `cargo deny check` or `just rust-deny`.
- `z.set` schemas now export as JSON Schema arrays with `uniqueItems: true`,
  map length constraints to `minItems`/`maxItems`, and reverse-encode to lists
  when their item schema is reversible.
- `z.map` schemas reverse-encode through keyed records when both key and value
  schemas are reversible.

### Changed

- Split synchronous container evaluation and async node, wrapper, and container
  continuations into focused Rust modules. Native behavior, public APIs, and
  Python-visible classes are unchanged.

## [0.9.0] - 2026-10-22

### Added

- Free-threaded CPython support: version-specific `cp314t`/`cp315t` wheels for
  Linux x86_64/aarch64 glibc, macOS x86_64/arm64, and Windows x64, with CI
  source tests, on-platform wheel smoke tests, and artifact verification.
  Free-threaded musllinux wheels are not published.

## [0.8.0] - 2026-10-21

### Added

- Recursive lazy schemas export as `$ref` definitions when they declare an
  `id`; draft output uses `$defs` and OpenAPI output uses
  `components/schemas`. Lazy factories run once per export.
- Object fields accept `.wire(name)` to use a separate input key. Parsing
  accepts the wire name, output and encoding use the shape key, and JSON Schema
  input/output modes follow the same split.
- String checks for ISO 8601 durations, HTTP/HTTPS URLs, hexadecimal strings,
  and IPv4/IPv6 CIDR notation, plus `z.codecs.iso_duration()` for
  ISO duration strings ↔ `timedelta`.
- `.min()`, `.max()`, and `.length()` on sets and `z.bytes()`, reporting
  `too_small`/`too_big` with `origin="set"` or `"bytes"`.
- Parse entry points accept a keyword-only `error=` callable that rewrites issue
  messages when issue data is materialized. Successful parses, `validate()`,
  and issue codes, paths, and params are unchanged.

## [0.7.0] - 2026-10-21

### Added

- Dataclass codecs accept `Annotated[T, schema]` field definitions, including
  codecs and async schemas, and resolve PEP 695 type aliases inside supported
  annotations. Generic aliases support ordinary type parameters, nested
  substitutions, and defaults referring to earlier parameters. Explicit
  `fields=` entries take precedence.
- `z.typed_object(TypedDictClass, shape)` produces a statically typed
  `TypedDict` result while preserving ordinary object policies and runtime
  behavior.
- `.brand(NewType)` applies a typing-only branded output type without changing
  runtime validation.

### Changed

- Move dataclass annotation resolution and schema inference into a private
  module, preserving validation, typing, and codec behavior.
- Dataclass inference now enforces Zodish schema metadata in `Annotated`, which
  was previously ignored. Multiple schema entries raise `TypeError`; unrelated
  annotation metadata remains ignored.

### Fixed

- Typed objects now reject required `TypedDict` fields that resolve to
  `MISSING`, including optional schemas and transforms. Defaults run before
  the native output check, optional keys retain their schema behavior, and
  sync/async validation reports aggregated `required` issues at field paths.
- Typed object key qualifiers are resolved with postponed annotations, and
  JSON Schema export preserves field metadata and codecs while marking
  required output keys and allowing defaulted input keys to be omitted.

## [0.6.0] - 2026-10-21

### Added

- `z.set(item)` validates Python sets with native element traversal and async
  callback composition. Sets are not representable in JSON Schema or reverse
  encoding.
- `z.map(key_schema, value_schema)` validates dictionary keys and values using
  the native record evaluator, with validated key and value issue paths.
- `z.string()` format checks for ULID, CUID, CUID2, Nano ID, JWT, E.164,
  base64, and base64url.

### Changed

- Split the Rust core into focused modules for errors, schema definitions,
  values, synchronous evaluation, JSON handling, runtime state, and async
  sessions. Native behavior, public APIs, and Python-visible classes are
  unchanged. A paired 22-scenario release comparison recorded median changes
  from 2.13% faster to 1.42% slower.

## [0.5.1] - 2026-10-21

### Fixed

- Intersection parsing bounds recursive dictionary merging at the native depth
  limit, raising `RecursionError` instead of overflowing the Rust stack for
  deeply nested or cyclic dictionaries.
- Synchronous codec combinators (`optional`, `nonoptional`, `nullable`,
  `record`, array, union, and tuple codecs) and dataclass codecs now validate
  encoded and decoded values once, so input/output transforms and refinement
  callbacks run exactly once per value as they do for direct and async codecs.
- Integer `multiple_of` checks with integral float divisors at or above
  `2**63` now use exact arithmetic instead of saturating the divisor to
  `i64::MAX`.

## [0.5.0] - 2026-10-21

### Changed

- Async validation is stable as of 0.5.0. Composable async callbacks, JSON
  parsing, codecs, dataclass codecs, and reverse encoding are no longer labeled
  experimental. Synchronous validation remains the default and unchanged.
- Lazy factories remain synchronous as a permanent API boundary. A lazy factory
  may return a schema containing async operations, so recursive async schemas
  are supported without async schema construction.
- Official wheels remain GIL-enabled CPython 3.14+ `abi3` artifacts.
  Free-threaded builds passed local macOS arm64 CPython 3.14t and 3.15t test
  runs, but free-threaded wheels are not published in 0.5.0.

### Fixed

- Async parsing now reports `required` for missing input at the root of object,
  array, tuple, record, intersection, discriminated-union, and lazy container
  schemas, matching synchronous parsing. Nested missing container fields use
  the same rule.

## [0.4.0] - 2026-10-21

### Added

- Experimental async validation through `parse_async`, `safe_parse_async`,
  `refine_async`, `super_refine_async`, and `transform_async`. A native
  resumable frame stack owns validation, container snapshots, paths, issues,
  lazy state, and callback continuations; Python only awaits the callback
  result and resumes the session. Async callbacks compose with objects, arrays,
  records, tuples, unions, intersections, discriminated unions, pipes, wrapper
  ordering, defaults, catches, synchronous lazy factories, and synchronous
  callbacks between suspensions. Sessions are thread-affine, isolate
  concurrent parses, participate in GC, and close rejected or explicitly
  abandoned coroutines on cleanup.
- `parse_json_async` and `safe_parse_json_async` parse JSON `str`, `bytes`, or
  `bytearray` input and await nested async callbacks. Schemas covered by the
  native JSON subset keep its fast path; other schemas use standard decoding
  followed by asynchronous validation. Invalid JSON preserves the existing
  `invalid_format` issue and position.
- `validate_async` returns whether asynchronous validation succeeds while
  propagating programming errors, matching `validate`.
- Additional async callback families: `z.preprocess_async`,
  `.default_factory_async()`, `.catch_async()`, and `.overwrite_async()`.
  Preprocessing and default factories await their result before child
  validation; async catch fallbacks run only after native validation failures;
  overwrite preserves the static output type. Async lazy factories remain
  unsupported.
- `z.codec_async`, `.decode_async()`/`.safe_decode_async()`, and
  `.encode_async()`/`.safe_encode_async()`. Async codecs preserve encoded and
  decoded schemas, wrappers, records, arrays, unions, and tuples; async reverse
  graphs use the same native continuation session. Sync codecs and reversible
  schemas also work through the async encoding entry points. Dataclass codecs
  support async field codecs through the same async methods while preserving
  field issue prefixes and dataclass defaults.
- `benchmarks/bench_async.py` measures synchronous schemas through
  `parse_async`, immediately completing callbacks, `asyncio.sleep(0)`
  suspension, sequential callbacks, nested failures, and concurrent parses of
  one schema, with optional retained/peak memory reporting.

## [0.3.0] - 2026-10-21

### Changed

- Arrays whose item schema is a primitive validator (string, integer, number,
  boolean, none, or unknown) use a native fast path, and exact lists snapshot
  through direct list iteration. A 1,000-integer parse improved from roughly
  31 µs to 5.8 µs in the local release benchmark.
- Lazy schema factories resolve once per lazy node per parse instead of once
  per visit, using a compact per-parse cache. Factories are still invoked again
  on subsequent parses.
- Object traversal pre-reads declared field values without copying exact-shape
  inputs, caches the unknown-key policy, and validates primitive fields without
  constructing a path. Recursive trees improved from 18.8 µs to 9.0 µs in the
  local release benchmark.
- Failure construction is cheaper: `ValidationError` formats its combined
  message lazily, and native failures retain a GC-aware native issue bundle
  until `.issues` is read. The first access materializes and caches the public
  `Issue` objects without copying params or running dataclass initialization.
  Checks that only need success or failure, including `validate()`, avoid both
  raw and Python issue conversion. Object failure improved from 2.77 µs to
  1.05 µs in the local release benchmark; inspecting the materialized issues
  takes 2.29 µs.
- Constraint, literal, enum, and primitive type failures reuse native error
  templates instead of rebuilding parameter dictionaries and messages. The
  last-union branch improved from 1.17 µs to 0.69 µs locally.
- Callback async guards fast-path common exact synchronous result types before
  falling back to `inspect.isawaitable` and `inspect.isasyncgen`. Refinement
  callbacks improved from 0.32 µs to 0.14 µs in the local benchmark.
- Small array and tuple snapshots use inline storage for up to four items, and
  lazy nodes check a last-resolved entry before scanning the per-parse cache.
  Recursive trees improved from 9.2 µs to 9.0 µs locally.
- Object parsing skips the unknown-key scan and temporary known-key map when
  the input contains no keys outside the shape, including when optional fields
  are absent. Object success improved from 0.53 µs to 0.38 µs in the local
  release benchmark.

### Added

- `Schema.parse_json()`, `.safe_parse_json()`, and `.validate_json()` accept
  `str`, `bytes`, or `bytearray` JSON input. A native fast path validates
  JSON-compatible objects and arrays with primitive leaves, numeric bounds and
  multiples, literals and enums, nullable/optional wrappers, optional object
  fields, and string/array length constraints. Other schemas fall back to
  standard JSON decoding and normal validation. Invalid JSON reports
  `invalid_format` with a `position`.
- CPython 3.15 support: the `abi3-py314` wheel runs on 3.15, CI covers 3.14 and
  3.15, and the package metadata declares both versions.
- Bidirectional codecs through `z.codec(input_schema, output_schema, *,
  decode=..., encode=...)`, with `.decode()`/`.encode()`,
  `.safe_decode()`/`.safe_encode()`, reverse validation through containers, and
  JSON Schema input/output selection. One-way operations such as transforms,
  refinements, coercions, defaults, catches, pipes, preprocessors, and lazy
  schemas make encoding unavailable.
- Built-in codecs: `z.codecs.iso_date()`, `iso_time()`, `iso_datetime()`,
  `decimal()`, `json_text()`, `path()`, and `bytes_base64()` with standard or
  URL-safe base64.
- Dataclass codecs through `z.codecs.dataclass(Cls, fields=None)`, mapping
  encoded dictionaries to dataclass instances. Field schemas are inferred from
  common type annotations, including nested dataclasses, lists, records, fixed
  tuples, optional fields, and unions, and may be overridden per field.
  Recursive dataclass cycles are rejected. Dataclass defaults may be omitted
  from input, and input/output-mode JSON Schema describe the encoded and decoded
  object shapes respectively.
- Public codec combinators: `z.codecs.array()`, `z.codecs.union()`,
  `z.codecs.tuple()`, and codec `.record()`, `.optional()`, `.nullable()`,
  `.nonoptional()`, `.nullish()` methods. Compound codecs now retain
  output-side JSON Schema across nested dataclasses and containers.
- Exclusive numeric comparisons (`.gt()`, `.gte()`, `.lt()`, `.lte()`), exact
  integer and tolerant float `.multiple_of()` checks, string
  `.starts_with()`/`.ends_with()`/`.includes()` predicates, and `.ipv6()`.
- JSON Schema export for exclusive bounds, `multipleOf`, string predicate
  patterns, and IPv6 formats, with multiple checks emitted through `allOf`.
- Fixed-length tuple typing: `z.tuple()` infers precise output tuples for up to
  four items; larger tuples and tuples with a rest schema return
  `tuple[Any, ...]`.
- Parse benchmarks covering successful and failing parses, a 1,000-element
  array, union branch position, recursive schemas, and a refinement callback.
- Packaging CI that builds the wheel and sdist on Ubuntu, macOS, and Windows,
  verifies artifact contents and version agreement, and installs and smoke-tests
  each artifact.

## [0.2.0] - 2026-10-20

### Added

- Immutable, composable schemas for CPython 3.14+, with a Rust validation core
  and a typed Python API.
- Primitive schemas: `z.string()`, `z.number()`, `z.integer()`, `z.boolean()`,
  `z.none()`, `z.unknown()`, and `z.instance_of()`.
- String constraints and transforms (`.min()`, `.max()`, `.regex()`, `.email()`,
  `.trim()`, `.lower()`, `.upper()`) and numeric constraints (`.min()`, `.max()`,
  `.positive()`, `.nonnegative()`, `.int()`).
- Object schemas with `.strict()`, `.strip()`, `.passthrough()`, `.extend()`,
  `.pick()`, `.omit()`, and `.partial()`, plus array, tuple, and record schemas.
- Choice schemas: `z.literal()`, `z.enum()`, `z.union()`, and `schema.or_()`.
- Composition through `.optional()`, `.nullable()`, `.nullish()`, `.default()`,
  `.default_factory()`, `.refine()`, `.transform()`, `.pipe()`,
  `z.preprocess()`, and `z.lazy()` for recursive schemas.
- `parse()` and `safe_parse()` with native-only evaluation, aggregated issues,
  nested error paths, union branch details, and JSON-serializable
  `ValidationError.to_dict()` output.
- Arbitrary-precision integer comparisons for bounds and literals, with
  type-exact literals and no implicit coercion.
- `Schema[Out, In]` typing, a `py.typed` marker, and strict mypy coverage.
- Maturin wheel and sdist builds for the CPython 3.14+ stable ABI, with no
  third-party runtime dependencies.

### Fixed

- Async callbacks, and callbacks returning awaitables, now raise `TypeError`
  instead of being accepted as valid refinement results.
- Defaults are typed and validated as input values, matching runtime behavior
  after a transform.
- A callback raising `ValidationError([])` now produces a `custom` issue
  instead of being treated as success.

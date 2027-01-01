# How to handle untrusted input

Keep the schema in application code. Pass the incoming data to the schema.

## Bound the request before parsing

Set a per-route byte limit at the server or proxy. Count bytes as they arrive,
including requests without a declared length. For compressed requests, limit
both the transmitted and decompressed sizes. Stop reading as soon as either
limit is exceeded. A check on an already buffered body cannot prevent the cost
of buffering it.

For a small JSON endpoint, a second check at the application boundary might
look like this. The 16 KiB limit is an example for this payload.

```python
from zodish import Failure, z

profile = z.object({"name": z.string().trim().min(1).max(80)}).strict()


def read_profile(body: bytes) -> tuple[int, dict]:
    result = profile.safe_parse_json(body, max_bytes=16 * 1024)
    if isinstance(result, Failure):
        first = result.error.issues[0]
        if first.code == "too_big" and first.params.get("origin") == "json":
            return 413, {"error": "body_too_large"}
        return 400, {"error": "invalid_profile"}
    return 200, result.data
```

The limit applies before JSON decoding and schema callbacks. For bytes and
bytearrays it counts the raw buffer, including any byte order mark. For text
it counts the UTF-8 representation. It cannot bound the number of validation
issues or the memory needed for the decoded object.

Use the parsed result for subsequent decisions. Enforce authentication and
authorization separately. See the [OWASP REST guidance](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html)
for request handling.

## Bound validation work

- Limit string lengths before regex checks and use reviewed, fixed patterns.
  Python regular expressions can spend considerable time backtracking.
- Bound collection sizes and nesting at ingestion. A schema constraint may
  run after the parser has already traversed the data.
- Prefer `z.discriminated_union()` when a tag selects a branch. Nested plain
  unions can multiply work and issue counts when all branches fail.
- Set deadlines and concurrency limits for I/O in async callbacks. CPU work
  still runs on the calling thread. Measure failure cases as well as successes.

## Keep executable inputs and diagnostics private

Construct schemas, dataclass types, defaults and callbacks from trusted code.
[Resolving Python annotations](https://docs.python.org/3/library/typing.html#typing.get_type_hints)
can execute code. A safe parse reports validation failures, while application
callbacks can still raise exceptions.

Map issues to a bounded list of public codes and known fields. Paths can contain
user keys. Messages, parameters, branch details and exception text may contain
private values. Log only the fields needed for operations, such as a request ID
and an approved error category. See [Handle errors](handle-errors.md) and
[OWASP logging guidance](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html).

Report project concerns using the [security policy](../../SECURITY.md).

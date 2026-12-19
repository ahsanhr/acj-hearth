# Backend tests

## Test types and organization

- **Mocked:** default backend suite; validation, auth and resource behavior with
  external persistence and other IO mocked.
- **Integration:** API/service behavior against real MongoDB, including rollback
  and competing operations. Retry fakes test control flow, not database guarantees.
- `accounts/`: account creation, updates, deletion, and permissions.
- `auth/`: login, tokens, cookies, and sessions.
- `boards/`, `todo_lists/`, `tasks/`: resource operations and access rules.
- `messages/`: scenario-organized unit/mocked tests and real-database API flows.
- `support/` and `conftest.py`: shared helpers and setup.

## Path groups

| Marker | Purpose |
| --- | --- |
| `happy_path` | Valid inputs and successful operations |
| `unhappy_path` | Validation, authentication, and authorization failures |
| `regression` | Stateful lifecycle, integrity, rollback, and concurrency checks |

Regression scenarios may include accepted and denied operations. All three
markers are needed for full coverage.

## Equivalence classes

Test representative inputs that share a validator or guard, rather than every
permutation. Keep distinct outcomes and minimum/maximum boundary cases separate.

| Area | Happy / valid classes | Unhappy / invalid classes |
| --- | --- | --- |
| Registration | Normalized email; preserved Unicode/whitespace password; length boundaries | Missing/wrong-type credentials; malformed email; short/long password; no ASCII digit or punctuation/symbol; unknown field |
| Profile | Partial/combined updates; unchanged email; name boundaries | Empty update; null/invalid fields; missing/incorrect confirmation; duplicate email |
| Identity | Live user/session | Missing token; revoked session; disabled/deleted user; expired, malformed, tampered, or mismatched JWT |
| Origins | Exact allowed origin | Missing/unlisted origin; denied preflight |
| Resources | Owner/member access; canonical relationships; task updates/deletion | Malformed/missing targets; unauthenticated/nonmember access; forbidden ownership changes |
| Sessions | Secure cookies; rotation; logout; owned-session management | Replay; expired/revoked/evicted session; foreign-session access |

- Shared guards use representative method/state pairings, not full cross-products.
- Wrong-password and unknown-email errors must match; JWT claims, algorithms,
  signatures, and retired keys remain distinct checks.
- Access-token expiration permits refresh; session expiration does not.
- Rollback checks intercept real writes; event gates control race ordering.

## Module guide

Both `accounts/` and `auth/` use these modules:

| Module | Purpose |
| --- | --- |
| `test_happy_paths.py` | Successful operations |
| `test_invalid_inputs.py` | Request and configuration validation |
| `test_authorization.py` | Identity and permission enforcement |
| `test_data_integrity.py` | Stored-state and lifecycle guarantees |
| `test_concurrency.py` | Competing operations |

`messages/` follows the same module categories. Its deletion rollback scenario
lives in `test_data_integrity.py`; shared retry behavior is not duplicated.

`accounts/test_rollback.py` owns shared transaction failure/retry checks.
See the [backend API guide](../README.md#api) for application behavior.

## Test setup

- Set `TEST_MONGODB_URI` in the environment or `backend/.env` (environment wins).
- Use a **disposable development replica set**, never production. Fixtures create
  and drop isolated `hearth_test_*` databases; they never fall back to `MONGODB_URI`.
- The default suite excludes integration and fullstack tests and does not need a
  MongoDB URI. Tests using `api`, `account`, `account_graph`, or `conversation`
  fixtures are marked as integration automatically.
- API integration fixtures explicitly run the migration command against their
  disposable database before creating app clients. Normal app startup only reads
  the latest migration marker.
- Without a test URI, integration tests skip locally. CI sets the URI explicitly
  so the integration job exercises real database behavior.
- CI supplies a local MongoDB 8 replica-set URI explicitly and starts the service
  from `backend/compose.yaml`, so a missing or unavailable database fails the job.
- TLS options follow the URI: local replica-set tests run without TLS, while SRV
  and explicitly TLS-enabled URIs use the certifi CA bundle.
- FastAPI runs in-process. No separate backend server or Caddy is required.

## Run

From the repository root, after `uv sync`:

```sh
# Default mocked backend suite; no MongoDB required.
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -q

# Real MongoDB integration suite, including the message e2e cases.
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -m integration -q

# Select a mocked path group; substitute unhappy_path or regression as needed.
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -m "happy_path and not integration" -q

# Select a feature; substitute auth, boards, tasks, or todo_lists as needed.
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests/accounts -q

# Inspect parameterized cases without executing them.
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests --collect-only -q
```

CI runs the mocked suite by default and runs `-m integration` with Python 3.13
and `uv run --frozen` after starting the disposable MongoDB replica set.
The reusable CI workflow runs on pull requests and non-main branch pushes, and the deployment workflow calls
it as a gate before deploying `main`. The backend job always stops the
service and removes its volume, including after test failures.

## Message test layers

- **Fast:** schema and serialization tests, mocked service IO/authorization, and
  HTTP validation with identity overridden. These need no MongoDB. Mocks test
  message logic, not authentication, membership correctness or transactions.
- **`e2e`:** real authentication → in-process FastAPI/service → disposable MongoDB.
  Covers message lifecycle, live permissions, pagination, rollback and competing
  writes. This is backend end-to-end coverage, not a browser/deployed-system test.
- Tests stay grouped by scenario, not by test layer. `e2e` is an additional marker
  alongside `happy_path`, `unhappy_path` or `regression`.

```sh
# Fast message tests; no database needed.
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests/messages -q

# Real-database message tests (requires TEST_MONGODB_URI).
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests/messages -m integration -q
```

The `e2e` marker applies to real-database message scenarios. Other tests that
request real database fixtures are marked `integration` during collection.
`fullstack` browser tests are excluded from the backend default and integration
commands.

The message tests enforce this contract: message text preserved verbatim,
1–5,000 characters,
no whitespace-only content; chronological cursor pagination with `_id` tie-breaker,
default limit 50 and maximum 100; `{items, nextCursor}` responses; malformed or
cross-list cursors return 400, invalid limits return 422. Authors alone may delete;
deletion returns a public tombstone with status 200, and subsequent edit/delete
attempts return `409 message_deleted`. Routes use `/lists/{list_id}/messages/`
and `/messages/{message_id}` under `/api/v1`.

[Frontend browser tests](../../frontend/tests/README.md) are separate.

For the real browser, HTTPS API, and MongoDB flow, see the [full-stack tests](../../e2e/README.md). Explicit `-m` expressions override the default test-layer filter.

# HEARTH backend

## Setup

See [Running locally](../README.md#running-locally) for dependencies, environment
configuration, MongoDB, and HTTPS hosting with Caddy or nginx. The root uv project
requires Python 3.13; MongoDB must be a **replica set** for transactions.

After setup, from the repository root:

```sh
cd backend
docker compose up -d --wait  # Local MongoDB only; skip for a configured remote DB.
../.venv/bin/python -m app.core.migrations
../.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Run from `backend/` to load its `.env`. Set `AUTH_SIGNING_SECRET` to at least
32 securely random bytes and `AUTH_ALLOWED_ORIGINS` to exact frontend origins
(e.g. `["https://localhost:5173"]`, no trailing slash). There is no fallback secret.
Refresh cookies require HTTPS; do not disable `Secure`. Same-site hosting is
preferred; unrelated sites require `AUTH_COOKIE_SAMESITE=none` and may still face
browser third-party-cookie restrictions. Compose is for local development, not
production; production MongoDB needs authentication, access controls, and TLS.

Database schema changes run as an explicit versioned migration before a
deployment. Run the migration command against the configured database before
starting new application containers:

```sh
cd backend
../.venv/bin/python -m app.core.migrations
```

The app startup performs a lightweight schema-version check and does not create
indexes or scan accounts. Migration v1 validates existing accounts and installs
the canonical indexes. Migrations serialize through a database lock with a
two-minute renewable lease; a failed migration leaves its version unrecorded so
the idempotent migration can be retried. The lock is released on normal errors;
after abrupt process death, its lease expires and another migration run can take
over.

Beanie 2.2.0 provides validated document inserts and ordinary reads for accounts,
sessions, boards, invitations, lists, tasks, messages, and privacy preferences. Its supported Python
range currently limits this project to Python 3.13. Each database receives its
own Document classes during application startup; shutdown releases that binding.
Beanie does not create indexes at startup: the explicit migrations own schema
changes. BSON ObjectIds and datetime values retain their storage types; task due
dates retain their ISO date strings.

Services use the narrow helpers in `app.core.odm`, which accept the existing
transaction session and require a positive limit for collection reads. Atomic
authorization guards, compare-and-swap updates, bulk cleanup, projections, and
aggregation continue to use PyMongo directly with the same transaction. Mocked
tests replace these IO boundaries; real MongoDB integration and full-stack HTTPS
tests verify the actual ODM behavior, transaction rollback, and database isolation.

Migration v2 installs social indexes. Migration v3 adds blocking and unread-inbox
indexes. Migration v4 adds shared rate-limit expiry and indexed substring
search, and backfills the separate `user_search` collection.
See [social behavior, assumptions, gaps, and API](SOCIAL.md) for the full
friend and direct-invitation flows.

Login attempts are limited to 20/minute per normalized email and 100/minute per
client IP; registration is limited to 10/minute per IP. The IP is taken only
from the direct connection (`request.client.host`), so forwarded headers must be
handled by a trusted proxy configuration before the app if needed. MongoDB
stores rolling-window admissions shared by every worker and instance using the
same database. Login's account and IP budgets commit together; denied attempts
consume neither budget. Buckets use server timestamps, majority writes, opaque
IDs, bounded timestamp lists, and an expiry index. Expired events are ignored
immediately even if TTL cleanup lags. Database failures fail closed with 503;
429 responses include `Retry-After`. No Redis service or new credentials are needed.
The old `AUTH_ABUSE_STORE_CAPACITY` setting is obsolete; TTL and per-bucket limits
bound the shared store rather than a process-local global key cap.

Password hashing and verification retain a per-process CPU gate (default two
slots); requests that cannot acquire a slot receive 429. Size worker count and
CPU capacity together. Password CPU capacity is separate from the shared attempt
budgets. Mocked API tests explicitly inject the local `AttemptLimiter` helper;
production always defaults to MongoDB, even when schema initialization is skipped.

## API

Paths start with `/api/v1`. Interactive documentation is available at `/docs`.

| Method | Path | Requirements |
| --- | --- | --- |
| POST | `/users` | Public; JSON `email`, `password` |
| POST | `/auth/login` | Allowed Origin; JSON `email`, `password` |
| POST | `/auth/refresh` | Allowed Origin and refresh cookie |
| POST | `/auth/logout` | Allowed Origin; clears refresh cookie |
| GET | `/auth/sessions` | Bearer JWT; lists own sessions |
| DELETE | `/auth/sessions/{session_id}` | Bearer JWT; closes own session |
| DELETE | `/auth/sessions` | Bearer JWT; closes all own sessions |
| GET | `/users/me` | Bearer JWT |
| PATCH | `/users/me` | Bearer JWT; `current_password` plus `name`, `email`, and/or `new_password` |
| GET | `/boards/{board_id}/settings` | Board owner; reads `allowInviteLinks` |
| PATCH | `/boards/{board_id}` | Board owner; `boardName`, `members`, and/or strict boolean `allowInviteLinks` |
| POST | `/users/me/disable` | Bearer JWT; disables account and closes all sessions |
| DELETE | `/users/me` | Bearer JWT; JSON `current_password`; deletes account and related data |
| PATCH | `/lists/{list_id}` | Bearer JWT; list/board owner; JSON `title` and/or `position: {x, y}` |
| POST | `/lists/{list_id}/messages/` | Bearer JWT; board member; JSON `message`, optional `replyTo` |
| GET | `/lists/{list_id}/messages/` | Bearer JWT; board member; optional `limit`, `cursor` |
| PATCH | `/messages/{message_id}` | Bearer JWT; author and board member; JSON `message` |
| DELETE | `/messages/{message_id}` | Bearer JWT; author and board member; returns tombstone |

- Creation returns **201** with `id`, `name`, `email`, `email_verified`; GET/PATCH
  return the same public fields with **200**. Creation does not log in or verify
  email. The initial name is the normalized email local part; duplicates return **409**.
- The account's MongoDB `_id`, exposed as `id`, is the permanent identity used by
  sessions, board memberships, list ownership, and message authorship. Account edits
  cannot change it. Deleting and creating a new account creates a new identity.
- Passwords require **15–128 characters**, an ASCII digit, and Unicode punctuation
  or a symbol. Spaces are preserved. Names are trimmed, nonunique, 1–128 characters.
- PATCH rejects null/unknown fields and empty updates. Actual email changes reset
  verification; email/password changes revoke all sessions and clear the cookie.
  Name-only changes and unchanged normalized email preserve sessions.
- DELETE returns **204**. Owned boards and descendants are deleted; other owners'
  boards survive with membership removed, departing-owned lists made ownerless,
  and departing-authored messages anonymized. Other users' tasks/replies remain.
  Reusing a deleted email creates a new identity without inherited relationships.
- The profile supports account edits, displays the permanent ID, and pages through
  all owned/shared boards. Email/password edits sign out all sessions; name edits
  keep the current session. Every account edit requires the current password.
- New board membership always requires the recipient to accept an invitation.
  Direct additions through board creation or membership updates are rejected,
  including when a legacy opt-in preference exists. Owners may still remove
  members or retain existing memberships while changing settings.
- Registration accepts an optional strict boolean `discoverable` (default true).
  It commits the account and initial privacy preference together. Signup explains
  discovery and offers an immediate opt-out; first-login onboarding confirms
  discovery and the Friends only / Anyone / Nobody invitation dropdown.
- Owners can rename boards, manage/revoke invitation links, and disable link-based
  joining. Disabling links atomically revokes all existing links; re-enabling does
  not restore them. Owners must create fresh links. Preferences live in separate
  `social_preferences` and `board_preferences` collections keyed by immutable IDs;
  no account/board backfill is required. Account deletion removes those preferences.
- Board/list/task APIs require bearer authentication and membership; list/task
  management requires list or board ownership. Some board/list operations
  exist only as internal services. `/auth/register` and `/auth/password` are retired.

### Messages

Message text is preserved verbatim, must contain non-whitespace content, and is
limited to 1–5,000 characters. Replies must target the same list; replies to deleted
placeholders are allowed. Creation returns **201**; edits and deletion return **200**.
Only authors may edit/delete, and they must still be board members. Deletion
physically replaces content with an anonymous `message deleted` tombstone while
preserving IDs, creation time and reply references. Editing or deleting a tombstone
returns **409 `message_deleted`**.

Listing returns `{ "items": [...], "nextCursor": "..." }`, ordered by creation
time then ID, oldest first. The default `limit` is 50 (maximum 100). Pass `nextCursor`
as `cursor` to continue; `null` means the last page. Invalid limits return **422**;
malformed or cross-list cursors return **400 `invalid_cursor`**. Cursors remain valid
after deleting the anchor message. Pagination is not a snapshot: new later messages
may appear on subsequent pages. All message writes use the existing account/board
transaction coordination.

### Saved note positions

`PATCH /api/v1/lists/{list_id}` accepts `{"position":{"x":120,"y":240}}`.
Coordinates are integer pixels relative to the board canvas, each from 0 to 5000.
Updates preserve omitted fields; empty updates, nulls, extra fields, fractions,
and out-of-range coordinates return **422**. The transaction checks board
membership and list/board ownership before writing. Board list responses include
saved positions; older lists without a position are automatically arranged by the
frontend. Shared positions use last-write-wins; clients fetch changes with Refresh.

## Authentication and errors

- **Tokens:** login/refresh return `access_token` and `token_type: "bearer"`; keep tokens in memory and send `Authorization: Bearer <token>`.
- **Expiry:** access tokens last up to 15 minutes; sessions expire after 30 days.
- **Cookies:** refresh uses an HttpOnly, Secure cookie scoped to `/api/v1/auth`; send `credentials: "include"`.
- **Origins:** login, refresh, and logout require an explicitly allowed Origin.
- **Refresh:** restore on startup, coordinate across tabs, and never blindly retry one-time rotation.
- **Sign-in required:** clear local auth on `reauthentication_required`, logout, password changes, or closing all sessions.
- **Frontend:** logout controls and automatic access-token renewal are implemented;
  refresh-cookie rotation is coordinated across tabs using Web Locks.
- **Errors:** `{ "error": { "code": "...", "message": "..." } }`; auth/account responses use `Cache-Control: no-store`.
- **422:** invalid fields; inputs are not echoed. **401:** invalid credentials.
- **503 `database_busy`:** transaction retries exhausted.
- **503 `operation_outcome_unknown`:** outcome unconfirmed, not necessarily rolled back; check state before retrying.
- **Retries:** at most three transaction attempts or commit confirmations; ambiguous commits never replay writes.
- **Signing secrets:** keep stable across restarts and shared across instances of the same service. During rotation, distribute verification keys first; retain the old key for 15 minutes + 30 seconds after its last issuance.
- **Logging:** never log credentials, hashes, tokens, or signing secrets; keep PyMongo payload logging disabled.

## Tests

See the [backend test guide](tests/README.md) for setup, equivalence classes,
coverage, and commands, or the [frontend test guide](../frontend/tests/README.md)
for browser tests.

Password recovery, email verification delivery, and account re-enablement
remain follow-up work. Shared attempt limits cover login, registration, and
limited social actions; they do not replace upstream traffic filtering.

### Resource validation and invitations

Board, list, and task titles are trimmed and limited to 1–128 Unicode code
points. Task descriptions are limited to 5,000 characters, completion accepts
JSON booleans only, and task updates must change at least one field. Board
creation/membership update payloads accept at most 1,000 member IDs.

Accept invitations with `POST /api/v1/boards/invitations/accept` and JSON
`{"token":"..."}` (maximum 512 characters). The old token-in-path endpoint is
retired; existing clients should reload the frontend. New share links carry the
token in `#invite=...`; startup captures and clears the fragment, and also
accepts/clears legacy query parameters. Board owners can list invitation metadata
with `GET /boards/{board_id}/invitations` and revoke an invitation with
`DELETE /boards/{board_id}/invitations/{invitation_id}` under `/api/v1`.

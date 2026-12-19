# Full stack browser tests

These tests launch the real frontend and FastAPI app over temporary HTTPS, use
Chromium, and connect to a disposable MongoDB replica set. No browser routes or
auth dependency overrides are used. The server fixture generates a unique
`hearth_test_*` database and drops it after stopping the app. Configure only
`TEST_MONGODB_URI`; the fixture never reads `MONGODB_URI` and skips when the
test URI is missing.

From the repository root:

```sh
TEST_MONGODB_URI='mongodb://localhost:27017/?replicaSet=rs0' uv run pytest e2e -m fullstack -q
```

Install Chromium once with `uv run playwright install chromium`. The local
HTTPS certificate is self signed and trusted only by this test's browser
context. The current scenario covers signup, real refresh-cookie issuance,
board/list creation, invitations and a second member, task creation/completion,
read-only task permissions, shared messages, persistence after reload, and
logout/session clearing.
The backend needs a MongoDB replica set for transaction support.

Invitation links carry the secret in `#invite=…`, so it is not sent in HTTP
requests or referrer headers. The UI strips the fragment at startup and submits
the token in the authenticated JSON body when the user accepts the invitation.

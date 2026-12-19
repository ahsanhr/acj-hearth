# ACJ Hearth

Hearth is a shared productivity app built around collaborative boards, task
lists, and messages. It uses a plain HTML/CSS/JavaScript frontend, a FastAPI
backend, and MongoDB.

## Project structure

```text
acj-hearth/
├── backend/
│   ├── app/
│   │   ├── main.py          # FastAPI entrypoint
│   │   ├── api/             # Routes and request dependencies
│   │   ├── core/            # Configuration, database, and security
│   │   ├── models/          # Stored document models
│   │   ├── schemas/         # Request/response validation
│   │   └── services/        # Business logic and transactions
│   ├── tests/              # Backend tests and testing guide
│   ├── compose.yaml        # Local MongoDB replica set
│   └── .env.example        # Backend configuration template
├── frontend/
│   ├── index.html          # Pages and forms
│   ├── css/                # Styles
│   ├── js/                 # UI logic and API calls
│   └── tests/              # Browser tests
├── docs/                   # Detailed setup and service documentation
├── Caddyfile               # Local HTTPS server and API proxy
└── pyproject.toml          # Python dependencies and tooling
```

## Running locally

Requires Python 3.13+, [uv](https://docs.astral.sh/uv/), and **Caddy or nginx**.
For local MongoDB, also start Docker Desktop. Commands below assume macOS and
start in the repository root. No npm install or frontend build is needed.

### 1. One-time setup

```sh
brew install uv
uv sync
cp backend/.env.example backend/.env  # Only if .env does not already exist.
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Paste the generated secret into `backend/.env` and confirm:

```env
MONGODB_URI=mongodb://localhost:27017/?replicaSet=rs0
MONGODB_DB_NAME=hearth
AUTH_SIGNING_SECRET=PASTE_GENERATED_VALUE_HERE
AUTH_ALLOWED_ORIGINS=["https://localhost:5173"]
AUTH_COOKIE_SAMESITE=lax
```

Use your development connection URI instead if MongoDB is remote. A replica set
is required. Keep `.env` private and reuse the signing secret between restarts.

### 2. Start the backend

```sh
cd backend
docker compose up -d --wait  # Skip when using remote MongoDB.
../.venv/bin/python -m app.core.migrations
../.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Wait for **Application startup complete** and leave the terminal running.

### 3. Start HTTPS hosting

Use **one** of the following; HTTPS is required for secure authentication cookies.

**Caddy:** install with `brew install caddy`, then update the `root` path in
`Caddyfile` to your checkout's absolute `frontend/` path. In a second terminal,
from the repository root:

```sh
caddy run --config ./Caddyfile --adapter caddyfile
```

If prompted, allow local certificate trust. For certificate warnings, run
`sudo caddy trust` with Caddy running, then restart the browser.

**nginx:** follow the [local HTTPS guide](docs/local-https.md#nginx) to configure
its certificate, frontend directory, and API proxy, then run:

```sh
nginx -t
brew services start nginx  # If already running: nginx -s reload
```

### 4. Open Hearth

Visit **https://localhost:5173**. Keep both the backend and HTTPS server running.
On subsequent runs, repeat steps 2–3 only; do not regenerate secrets/certificates.

Stop FastAPI/Caddy with Ctrl+C, or nginx with `brew services stop nginx`.
Stop local MongoDB with `docker compose stop` from `backend/`.

## Continuous integration

Pull requests and pushes to branches other than `main` run separate Python lint,
frontend lint, mocked backend tests, MongoDB integration tests, mocked-API
Chromium tests, real full-stack HTTPS E2E tests, and deployment validation jobs. Deployment validation checks shell syntax and Compose configuration and
runs mocked deployment control-flow tests without AWS access. The deployment
workflow calls these checks before deploying to the existing AWS instance from
`main`. Backend tests start the disposable MongoDB 8 replica set from
`backend/compose.yaml`; CI points both MongoDB settings at that local service
and never reads a developer `.env` file. The fast browser suite mocks API
responses; the full-stack suite uses real HTTPS, authentication cookies, FastAPI,
and an isolated MongoDB database. See the [backend test guide](backend/tests/README.md)
and [full-stack test guide](e2e/README.md) for local test setup.

## Using the board

Sign up or log in to see **Your boards** on the home page. Open any board card,
or choose a board in the navigation bar. Use **Home** to return to all your boards.
Create boards or join with invitation tokens/links from the home page.

Inside a board, create your own list, shown as a post-it note. Add tasks, toggle
completion, or edit/delete tasks in lists you manage. Drag the **Move note** handle
to arrange a list; its position is saved to MongoDB and shared with members.
You can also focus the handle and use arrow keys (Shift for larger steps).
Scroll the corkboard to reach notes beyond the viewport.
Board owners can manage/move everyone's lists and generate invitation links;
other members can read all lists but only edit/move their own.

The frontend restores sessions through the secure refresh cookie, keeps access
tokens in memory, and renews expired tokens once before returning to login.
Modern browsers use Web Locks to coordinate refresh-cookie rotation across tabs.
Changes are not pushed live: use **Refresh** to fetch other members' updates.
Expand **Messages** on any list to read and send messages or replies. All board
members can participate, even on lists they cannot edit. Authors can edit or
delete their own messages; deletion leaves an anonymous placeholder so replies
remain intact. Text is limited to 5,000 characters and cannot be whitespace-only.
Use **Load more messages** to continue through the conversation chronologically and
**Refresh messages** to reload the conversation. Failed writes preserve drafts.
Board/list renaming and deletion are not exposed in this UI.
Existing lists without saved positions are arranged automatically until moved.

For details, see the [HTTPS setup guide](docs/local-https.md),
[backend API guide](backend/README.md), and [backend test guide](backend/tests/README.md).

# Hearth on the shared EC2 host

See [the deployment plan](../PLAN.md) for the GitHub activation and verification
checklist. Main-branch deployments are gated on the reusable CI quality checks.

Target: `i-035351993b4aa973a`, `us-east-2` (Ohio), Ubuntu ARM64.
Elastic IP: `16.58.37.184`. Domain: `thehearthsocial.com` (GoDaddy DNS).

## Isolation

`deploy/ec2/compose.yaml` creates a separate `hearth` Compose project. It does
not manage the existing knowledge-graph services. The API has no published port.
The Hearth web container publishes only `127.0.0.1:18080` for host-local checks.
It also joins the existing external `knowledge-graph_default` network, where the
public Caddy proxy can reach it as `hearth-web:8080`.

The API uses the repository's locked Python dependencies and runs as a non-root
user with a read-only filesystem. Both containers have memory/CPU limits and
rotating logs. MongoDB remains external; no database container is created.

Production settings live at `/etc/hearth/hearth.env`, owned by root with mode
`0600`. Never commit this file, put it in SSM Run Command parameters, or include
it in a container image. Transfer secrets through an encrypted SSM port-forwarding
session (or another approved secret transfer mechanism). The Docker build context
uses an allowlist in `.dockerignore` to exclude local credentials and environments.

Required settings:

- `MONGODB_URI`: existing remote MongoDB URI; allow the server's Elastic IP `/32`
  in the cluster's network access settings.
- `MONGODB_DB_NAME`: application database.
- `AUTH_SIGNING_SECRET`: strong, persistent production-only secret.
- `AUTH_ALLOWED_ORIGINS=["https://thehearthsocial.com"]`
- `AUTH_COOKIE_SAMESITE=lax`

The backend checks the replica set and verifies a schema version marker at
startup. The deployment script runs the explicit migration CLI from the new
image before switching containers; completed versions skip their validation and
DDL on later deployments. Use an account/database approved for this application. Do not regenerate
the signing secret on each deployment.

## Initial manual build (before CI activation)

Upload the source to `/opt/hearth/app`, without local virtual environments or
`.env` files, then run:

```sh
docker compose -f /opt/hearth/app/deploy/ec2/compose.yaml config --quiet
docker compose -f /opt/hearth/app/deploy/ec2/compose.yaml build
docker compose -f /opt/hearth/app/deploy/ec2/compose.yaml up -d --wait --wait-timeout 120
curl --fail http://127.0.0.1:18080/ -o /dev/null
```

These commands affect only Hearth. Do not run `docker compose down` in the
knowledge-graph project or restart the Docker daemon.

## Public proxy integration

The existing `knowledge-graph-web-1` container owns ports 80/443 and TLS. Add the
sites from `deploy/ec2/proxy-sites.caddy` to its Caddyfile **in its deployment
source repository** so subsequent releases preserve them. Its current host file
is inside a versioned knowledge-graph release; editing that file alone does not
make the routing persistent across releases.

Back up the existing Caddyfile first, preserve its existing site, validate the
combined configuration, then gracefully reload (do not restart the container):

```sh
docker exec knowledge-graph-web-1 caddy validate --config /etc/caddy/Caddyfile
docker exec knowledge-graph-web-1 caddy reload --config /etc/caddy/Caddyfile
```

The existing bind mount is a single file. To change that live host file, write
its content **in place** rather than atomically replacing its inode. Otherwise,
the container can continue seeing the previous file. On validation/reload failure,
restore the backup in place and reload the known-good configuration.

## GoDaddy DNS

First record the existing DNS values for rollback. Replace conflicting parked
website records, but leave email (MX/TXT) records alone:

| Type | Name | Value |
| --- | --- | --- |
| A | `@` | `16.58.37.184` |
| CNAME | `www` | `thehearthsocial.com` |

Remove conflicting A records for `@`. Remove AAAA records for these web names
unless IPv6 has been separately configured for this server. Caddy issues HTTPS
certificates once DNS resolves to this server. `www` redirects to the apex.
Do not consider the deployment complete until HTTPS, sign-in, and session refresh
work through the actual domain.

## GitHub deployments

`.github/workflows/ci.yml` runs Python/frontend lint, backend tests against a
disposable local MongoDB replica set, mocked-API Chromium tests, and deployment
configuration/rollback tests on PRs and non-main branch pushes.
A push/merge to `main` calls those same checks, builds both ARM64 images on GitHub,
pushes them to ECR, and invokes the fixed `Hearth-Deploy` SSM document.
You can also use Actions → Deploy Hearth → Run workflow on `main`.
PR workflows never receive deployment credentials. All quality checks must pass before image publishing and deployment.

AWS setup for this account is provisioned:

- OIDC provider: `https://token.actions.githubusercontent.com`.
- Role: `arn:aws:iam::679289940338:role/HearthGitHubDeploy`.
- Trust: only `repo:ahsanhr@191168147/acj-hearth@1371612510:ref:refs/heads/main`, audience
  `sts.amazonaws.com` (see `github-trust.json`).
- Permissions: push only `hearth-api`/`hearth-web`; invoke only `Hearth-Deploy`
  on `i-035351993b4aa973a`; read command results (see `github-permissions.json`).
- Both ECR repositories use immutable tags and basic scan-on-push. Each tag is
  `<commit SHA>-<GitHub run ID>-<attempt>`, so reruns cannot overwrite images.
- The instance's existing role already has ECR read access; it was not changed.

No GitHub secrets/variables, SSH keys, or long-lived AWS keys are required. ECR
image storage is billable. Monitor storage and periodically remove images that
are no longer needed, retaining the active and rollback versions.

**Activation:** commit these files and merge/push them to `main`. AWS resources
alone do not activate the workflow. Protect `main` with PR review requirements;
any trusted code merged there can publish application images.

On the server, `deploy.sh` is root-owned at
`/opt/hearth/app/deploy/ec2/deploy.sh`. It takes only a validated image tag,
locks `/opt/hearth/deploy.lock`, pulls both images before changing containers,
runs backward-compatible versioned migrations before changing containers,
reconciles the separate name-search projection after replacing old writers,
and checks database readiness plus frontend/API responses. A failed search
reconciliation also restores the previous image pair. On failure it
restores the previous image pair and returns a failing deployment result.
Deployments are serialized, and superseded commits are skipped. Expect a brief
Hearth restart during updates; the knowledge-graph services are not restarted.

`/opt/hearth/deployment.env` records the successful image pair, and
`/opt/hearth/deployment.env.previous` records the rollback pair. These files
contain image references, not application secrets. ECR login credentials use a
temporary Docker config directory that is removed after deployment.

For a manual image rollback, run `deploy.sh` with a previously successful tag.
Image rollback does not undo database changes; future migrations must remain
compatible with the previous application version.

CI updates application images, not its own privileged host script or Compose
configuration. This change updates `deploy.sh` to run name reconciliation after
rollout; install the updated host script before merging the application change.
An administrator must review and install changes to `deploy.sh`,
`compose.yaml`, IAM policies, or the SSM document separately. The GitHub-to-production flow has passed on `main` through image publishing,
SSM rollout, and instance-local health checks. Public HTTPS requires restoring
the missing Hearth routes in the separate shared proxy; that approval is pending.

## Operations and rollback

```sh
cd /opt/hearth/app
# Status and recent app logs (never enable credential/payload debug logging)
docker compose --env-file /opt/hearth/deployment.env -f deploy/ec2/compose.yaml ps
docker compose --env-file /opt/hearth/deployment.env -f deploy/ec2/compose.yaml logs --tail 50 hearth-api

# Stop Hearth only, leaving the existing project running
docker compose --env-file /opt/hearth/deployment.env -f deploy/ec2/compose.yaml stop
```

If removing Hearth, remove its public proxy site blocks and validate/reload the
proxy before stopping the Hearth containers. Keep the previous images locally
and in ECR for application rollback. Do not use global Docker prune commands on
this shared host.

The existing EC2 instance, disk, public IPv4, and network traffic remain billable.
Credit eligibility and expiry must be checked separately. There is no additional
Lightsail instance.

The readiness checks accept a 404 only for legacy rollback images that predate
`/api/v1/health/ready`; a 503 from a current image fails the rollout. Legacy images
without the migration module preserve the existing schema during rollback.

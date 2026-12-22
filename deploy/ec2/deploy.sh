#!/usr/bin/env bash
# Installed on the host by an administrator; CI may supply only an image tag.
set -euo pipefail
umask 077

TAG=${1:-}
[[ $# == 1 && "$TAG" =~ ^[a-f0-9]{40}-[0-9]+-[0-9]+$ ]] || {
    echo 'Expected <40-character commit SHA>-<run ID>-<attempt>' >&2
    exit 2
}
ROOT=${HEARTH_DEPLOY_ROOT:-/opt/hearth}
REGISTRY=679289940338.dkr.ecr.us-east-2.amazonaws.com
COMPOSE="$ROOT/app/deploy/ec2/compose.yaml"
STATE="$ROOT/deployment.env"
# Explicit image references from the state files must win over inherited variables.
unset HEARTH_API_IMAGE HEARTH_WEB_IMAGE
exec 9>"$ROOT/deploy.lock"
flock -w 600 9

# Seed rollback references for the original, locally built deployment.
if [[ ! -s "$STATE" ]]; then
    printf '%s\n' 'HEARTH_API_IMAGE=hearth-hearth-api:latest' \
        'HEARTH_WEB_IMAGE=hearth-hearth-web:latest' > "$STATE"
fi
NEXT=$(mktemp "$ROOT/deployment.next.XXXXXX")
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d "$ROOT/docker-auth.XXXXXX")
trap 'rm -rf "$DOCKER_CONFIG"; rm -f "$NEXT"' EXIT
printf 'HEARTH_API_IMAGE=%s/hearth-api:%s\nHEARTH_WEB_IMAGE=%s/hearth-web:%s\n' \
    "$REGISTRY" "$TAG" "$REGISTRY" "$TAG" > "$NEXT"

compose() { docker compose --env-file "$1" -f "$COMPOSE" "${@:2}"; }
smoke_test() {
    curl --fail --silent --show-error --retry 5 --retry-delay 2 --max-time 15 \
        http://127.0.0.1:18080/ --output /dev/null &&
    # Legacy rollback images predate /health/ready; 404 preserves their old checks.
    # A new image reporting 503 must fail readiness and trigger rollback.
    [[ $(curl --silent --show-error --max-time 15 --output /dev/null \
        --write-out '%{http_code}' \
        http://127.0.0.1:18080/api/v1/health/ready) =~ ^(200|404)$ ]] &&
    [[ $(curl --silent --show-error --max-time 15 --output /dev/null \
        --write-out '%{http_code}' --request POST \
        --header 'Origin: https://thehearthsocial.com' \
        http://127.0.0.1:18080/api/v1/auth/refresh) == 401 ]]
}

aws ecr get-login-password --region us-east-2 |
    docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
compose "$NEXT" config --quiet
# Pull both images before touching running containers. Never build on this host.
compose "$NEXT" pull
# Migrations are versioned, idempotent, and backward-compatible with the live app.
# A failure leaves the current containers and image state unchanged.
compose "$NEXT" run --rm --no-deps --pull never hearth-api \
    /app/.venv/bin/python -c '
import importlib.util
import runpy
if importlib.util.find_spec("app.core.migrations") is not None:
    runpy.run_module("app.core.migrations", run_name="__main__")
else:
    print("Legacy image: preserving the existing schema.")
'
cp "$STATE" "$STATE.previous"
if compose "$NEXT" up -d --no-build --pull never --wait --wait-timeout 180 &&
    # Reconcile names written by the previous app during the pre-rollout migration.
    # Keep the canonical users collection compatible with rollback images.
    compose "$NEXT" run --rm --no-deps --pull never hearth-api \
        /app/.venv/bin/python -c '
import importlib.util
import runpy
if importlib.util.find_spec("app.core.name_search") is not None:
    runpy.run_module("app.core.name_search", run_name="__main__")
' && smoke_test; then
    mv "$NEXT" "$STATE"
    echo "Hearth deployed: $TAG"
else
    echo 'Deployment failed; restoring previous Hearth images.' >&2
    if compose "$STATE.previous" up -d --no-build --pull never --wait --wait-timeout 180 && smoke_test; then
        echo 'Previous Hearth deployment restored.' >&2
    else
        echo 'ROLLBACK FAILED: inspect Hearth immediately.' >&2
    fi
    exit 1
fi

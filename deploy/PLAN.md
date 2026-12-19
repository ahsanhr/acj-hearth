# GitHub-to-EC2 deployment plan

## Current status

- Hearth is running on the existing EC2 instance `i-035351993b4aa973a` in
  `us-east-2`, alongside the separate knowledge-graph Docker Compose project.
- Domain: `https://thehearthsocial.com`; Elastic IP: `16.58.37.184`.
  The shared knowledge-graph proxy currently lacks the Hearth routes; restoring
  them remains a separately requested approval. Instance-local Hearth is healthy.
- MongoDB remains on the existing external cluster.
- The existing deployment configuration is restored from `feat/auto-deploy`.
  GitHub deployments run after all lint, test, and deployment-validation checks
  pass. The GitHub OIDC → ECR → SSM rollout and instance health checks have
  passed on main. The role trusts the repository's immutable IDs on main.
- Activation is authorized as part of the reviewed Phase 1 CI/CD changes.

## Already prepared

- `.github/workflows/ci.yml`: reusable quality checks for PRs and branch pushes.
- `.github/workflows/deploy.yml`: main-branch deployments gated on those checks.
- `deploy/ec2/deploy.sh`: serialized image updates, health checks, and rollback.
- `deploy/ec2/compose.yaml`: isolated Hearth services with configurable images.
- ECR repositories: `hearth-api` and `hearth-web`, with immutable image tags.
- GitHub OIDC provider and `HearthGitHubDeploy` IAM role, restricted to
  `ahsanhr/acj-hearth` on `main`.
- `Hearth-Deploy` SSM document: allows only a validated image tag to be passed
  to the installed host script, rather than arbitrary remote shell commands.
- Host deployment script and Compose configuration installed; existing containers
  were not restarted during CI setup.
- Production secrets remain on the server in `/etc/hearth/hearth.env`. No GitHub
  secrets or long-lived AWS keys are needed.

## Activation checklist

1. Review the local changes, including the earlier Docker deployment files.
   Ensure no `.env`, private keys, or database credentials are included.
2. Preserve the Hearth domain routes in the **knowledge-graph source repository**.
   The active shared proxy currently lacks these routes. Restore and persist
   them only after the separate approval. The required blocks are in
   `deploy/ec2/proxy-sites.caddy`.
3. Create a feature branch, commit the reviewed changes, push it, and open a PR
   against `main`. Do not push directly to `main` unless ready to deploy.
4. Confirm GitHub Actions is enabled and all PR checks pass. The workflow uses a
   disposable MongoDB replica set, not the production cluster. PRs do not deploy.
5. Review main-branch protection with the repository owner; require passing checks
   and PR review where available.
6. Merge the PR into `main` when ready. That merge will trigger the first
   automated production deployment and briefly restart Hearth only.
7. Watch GitHub Actions through image publishing and the SSM deployment result.
8. Verify HTTPS, sign-in, session refresh, and a board operation through the real
   domain. Also verify the existing knowledge-graph app still works.
9. Confirm `/opt/hearth/deployment.env` records the new ECR image pair and that
   rollback references are retained. Only then consider CI/CD verified end to end.

## Behavior after activation

- PR opened/updated against `main`: run Python/frontend lint, backend and browser tests,
  and deployment configuration/rollback checks; no production access.
- Push/merge to `main`: run tests, build ARM64 images on GitHub, push uniquely
  tagged images to ECR, and invoke `Hearth-Deploy` through SSM.
- Deployments are serialized. Superseded main commits are skipped before rollout.
- The host pulls both images before changing containers, checks readiness and
  frontend/API responses, and attempts to restore the prior image pair on failure.
- A manual workflow run is supported on `main`.
- No knowledge-graph services, database containers, or public proxy configuration
  are managed by Hearth's deployment script.

## Validation so far

- Deployment-script tests cover success, initial rollback state, invalid tags,
  pull/migration failure, readiness/API failure, rollout failure, and rollback failure.
- Backend and browser test results are reported by GitHub Actions for each revision.
- Workflow validation, Bash syntax, Compose configuration, and diff checks passed.
- IAM simulation allowed the specific Hearth document/instance and denied the
  general-purpose `AWS-RunShellScript` document for the GitHub role.
- Require every PR quality check to pass before merging, including the full
  backend suite against a disposable replica set.
- The GitHub OIDC → ECR → SSM path passed live rollout and instance checks.
  Public HTTPS routing remains blocked on the separate shared-proxy approval.

## Operational boundaries

- Workflow deployments update application images only. Host scripts, Compose,
  IAM policies, and the SSM document require a separate administrator-reviewed
  installation when changed.
- Image rollback does not undo database migrations. Keep future migrations
  compatible with the previous release.
- Retain active and rollback images. Do not use global Docker prune commands on
  the shared server.
- ECR storage and existing EC2 resources remain billable; credits depend on their
  eligibility and expiration.

See [the EC2 deployment guide](ec2/README.md) for architecture, DNS, permissions,
and operational commands.

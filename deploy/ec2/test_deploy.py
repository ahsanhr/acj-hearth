"""Exercise deployment control flow without AWS, Docker, or production secrets."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("deploy.sh")
TAG = "a" * 40 + "-123-1"
OLD = "HEARTH_API_IMAGE=old-api\nHEARTH_WEB_IMAGE=old-web\n"


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.state = self.root / "deployment.env"
        self.state.write_text(OLD)
        self.log = self.root / "commands.jsonl"
        self.stub(
            "aws",
            """
import json, os, sys
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps(['aws'] + sys.argv[1:]) + '\\n')
print('temporary-test-token')
""",
        )
        self.stub("flock", "pass")
        self.stub(
            "docker",
            """
import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_LOG'], 'a') as f: f.write(json.dumps(args)+'\\n')
if 'login' in args: sys.stdin.read()
mode = os.environ['FAKE_MODE']
if 'pull' in args and mode == 'pull-fail': sys.exit(1)
if 'run' in args and mode == 'migration-fail': sys.exit(1)
if 'run' in args and mode == 'search-reconcile-fail':
    if any('app.core.name_search' in arg for arg in args): sys.exit(1)
if 'up' in args:
    previous = any(a.endswith('.previous') for a in args)
    if mode == 'rollback-fail' or (mode == 'deploy-fail' and not previous): sys.exit(1)
""",
        )
        self.stub(
            "curl",
            """
import os, sys
is_ready = any('/health/ready' in arg for arg in sys.argv)
if is_ready:
    print('503' if os.environ['FAKE_MODE'] == 'bad-ready' else '200', end='')
    sys.exit(0)
if '--write-out' in sys.argv:
    print('500' if os.environ['FAKE_MODE'] == 'bad-api' else '401', end='')
""",
        )

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/usr/bin/env python3\n" + body + "\n")
        path.chmod(0o755)

    def run_deploy(self, mode="success", tag=TAG):
        env = dict(
            os.environ,
            HEARTH_DEPLOY_ROOT=str(self.root),
            PATH=f"{self.bin}:{os.environ['PATH']}",
            FAKE_LOG=str(self.log),
            FAKE_MODE=mode,
        )
        result = subprocess.run(
            ["bash", str(SCRIPT), tag], env=env, capture_output=True, text=True
        )
        self.assertFalse(list(self.root.glob("docker-auth.*")))
        self.assertFalse(list(self.root.glob("deployment.next.*")))
        self.commands = (
            [json.loads(line) for line in self.log.read_text().splitlines()]
            if self.log.exists()
            else []
        )
        return result

    def test_success_promotes_image_pair(self):
        result = self.run_deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state.read_text().count(TAG), 2)
        self.assertEqual(self.state.with_suffix(".env.previous").read_text(), OLD)
        rollout = next(c for c in self.commands if "up" in c)
        self.assertIn("--no-build", rollout)
        self.assertIn("never", rollout)
        migration = next(
            i
            for i, command in enumerate(self.commands)
            if any("app.core.migrations" in arg for arg in command)
        )
        reconciliation = next(
            i
            for i, command in enumerate(self.commands)
            if any("app.core.name_search" in arg for arg in command)
        )
        self.assertLess(migration, self.commands.index(rollout))
        self.assertLess(self.commands.index(rollout), reconciliation)

    def test_first_deployment_seeds_local_rollback_images(self):
        self.state.unlink()
        result = self.run_deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        previous = self.state.with_suffix(".env.previous").read_text()
        self.assertIn("hearth-hearth-api:latest", previous)
        self.assertIn("hearth-hearth-web:latest", previous)

    def test_invalid_tag_never_calls_aws_or_docker(self):
        result = self.run_deploy(tag="main; touch /tmp/unsafe")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_pull_does_not_change_containers(self):
        result = self.run_deploy("pull-fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("up" in c for c in self.commands))
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_migration_does_not_change_containers_or_state(self):
        result = self.run_deploy("migration-fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(
            any(
                "app.core.migrations" in argument
                for command in self.commands
                for argument in command
            )
        )
        self.assertFalse(any("up" in command for command in self.commands))
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_rollout_restores_previous_images(self):
        result = self.run_deploy("deploy-fail")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Previous Hearth deployment restored", result.stderr)
        self.assertEqual(sum("up" in c for c in self.commands), 2)
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_search_reconciliation_restores_previous_images(self):
        result = self.run_deploy("search-reconcile-fail")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Previous Hearth deployment restored", result.stderr)
        self.assertEqual(sum("up" in c for c in self.commands), 2)
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_readiness_check_triggers_rollback(self):
        result = self.run_deploy("bad-ready")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(sum("up" in command for command in self.commands), 2)
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_api_smoke_check_triggers_rollback(self):
        result = self.run_deploy("bad-api")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(sum("up" in c for c in self.commands), 2)
        self.assertEqual(self.state.read_text(), OLD)

    def test_failed_rollback_is_reported(self):
        result = self.run_deploy("rollback-fail")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ROLLBACK FAILED", result.stderr)
        self.assertEqual(self.state.read_text(), OLD)


if __name__ == "__main__":
    unittest.main()

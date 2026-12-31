import json
import os
import subprocess
import unittest
from copy import deepcopy

from scripts.render_game_release import COMPOSE, MIGRATION_COMPOSE, ROOT, migration_job, render


class ReleaseComposeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(PATH=os.environ["PATH"], HOME=os.environ["HOME"], COMPOSE_ENV_FILES="/dev/null",
                   GAME_REPOSITORY="registry.example.org/game", GAME_SHA256="a" * 64,
                   SLIME_REALTIME_ORIGINS="https://game.example.org", DB_HOST="db.example.org",
                   DB_NAME="world", GAME_API_USER="api", GAME_WORKER_USER="worker",
                   GAME_API_PASSWORD_FILE="/unused/api", GAME_WORKER_PASSWORD_FILE="/unused/worker")
        cls.model = json.loads(subprocess.check_output(COMPOSE, cwd=ROOT, env=env))

        env.update(GAME_MIGRATION_USER="owner", GAME_MIGRATION_PASSWORD_FILE="/unused/owner")
        cls.maintenance = json.loads(subprocess.check_output(MIGRATION_COMPOSE, cwd=ROOT, env=env))

    def test_migration_stays_suspended_and_uses_separate_role(self):
        job = migration_job(self.model, self.maintenance)
        self.assertTrue(job["spec"]["suspend"])
        pod = job["spec"]["template"]["spec"]
        self.assertEqual(pod["containers"][0]["args"], ["python", "-m", "app.db"])
        self.assertEqual(pod["volumes"][1]["secret"]["secretName"], "game-migrate")
        for key, value in (("DB_USER", "api"), ("DB_NAME", "other")):
            model = deepcopy(self.maintenance)
            model["services"]["migrate"]["environment"][key] = value
            with self.assertRaises(ValueError):
                migration_job(self.model, model)

    def test_candidate_matches_compose(self):
        result = render(self.model)
        self.assertNotIn("/unused/", json.dumps(result))
        api, worker, endpoint = result["items"]
        for role, item in (("api", api), ("worker", worker)):
            source = self.model["services"][role]
            self.assertNotIn("build", source)
            self.assertEqual(item["spec"]["replicas"], 0)
            pod = item["spec"]["template"]["spec"]
            app = pod["containers"][0]
            self.assertEqual(app["image"], "registry.example.org/game@sha256:" + "a" * 64)
            self.assertEqual({e["name"]: e["value"] for e in app["env"]}, source["environment"])
            self.assertEqual(app.get("args"), source.get("command"))
            self.assertEqual(pod["volumes"][1]["secret"]["secretName"], "game-" + role)
            self.assertEqual(source["stop_grace_period"], "1m0s")
            self.assertEqual(pod["terminationGracePeriodSeconds"], 60)
        web = api["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(web["readinessProbe"]["httpGet"], {"path": "/readyz", "port": 18080})
        self.assertEqual(endpoint["spec"]["selector"], api["spec"]["selector"]["matchLabels"])
        self.assertEqual(self.model["services"]["api"]["environment"]["SLIME_SECURITY_MODE"], "on")

    def test_unsafe_changes_are_rejected(self):
        for change in ({"image": "game:latest"}, {"build": {"context": "."}},
                       {"volumes": ["./local:/srv"]}, {"profiles": []}, {"command": ["other"]}):
            model = deepcopy(self.model)
            model["services"]["worker"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                render(model)
        for key in ("DB_USER", "DB_HOST", "UNEXPECTED_SECRET"):
            model = deepcopy(self.model)
            model["services"]["worker"]["environment"][key] = "api"
            with self.subTest(key=key), self.assertRaises(ValueError):
                render(model)

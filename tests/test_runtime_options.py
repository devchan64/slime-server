from unittest import TestCase
from unittest.mock import patch
import os
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from app.runtime_options import configure_official_protection


class RuntimeOptionsTests(TestCase):
    def test_modes(self):
        module = SimpleNamespace(OfficialGameProtection=object)
        for stage, mode, active in (("service", None, True), ("prod", None, True),
                                    ("dev", None, False), ("local", "on", True),
                                    ("service", "off", False)):
            settings = {"APP_ENV": stage}
            if mode:
                settings["SLIME_SECURITY_MODE"] = mode
            with self.subTest(stage=stage, mode=mode), patch.dict(os.environ, settings, clear=True), \
                    patch.dict(sys.modules, {"slime_security.game_http": module}):
                api = FastAPI()
                configure_official_protection(api)
                self.assertEqual(bool(api.user_middleware), active)

    def test_no_silent_downgrade(self):
        with patch.dict(os.environ, {"APP_ENV": "service"}, clear=True), \
                patch.dict(sys.modules, {"slime_security.game_http": None}):
            with self.assertRaises(RuntimeError):
                configure_official_protection(FastAPI())
            os.environ["SLIME_SECURITY_MODE"] = "of"
            with self.assertRaises(ValueError):
                configure_official_protection(FastAPI())

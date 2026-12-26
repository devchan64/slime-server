from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from app.game_ledger import load_game_ledger
from app.domain.health_precision import display_health_ceiling, read_health_hundredths, write_health_hundredths
from app.domain.player_precision import read_attribute_hundredths


class GameDataTests(TestCase):
    def test_public_catalog(self):
        docs = load_game_ledger()
        self.assertIn("config.cities.index", docs)
        self.assertIn("config.monsters.index", docs)
        self.assertFalse(any(key.startswith("config.sponsorship.") for key in docs))

    def test_invalid_references_and_duplicate_id(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            index = root / "index.yaml"
            for ref in ("missing.yaml", "../outside.yaml", "/outside.yaml"):
                index.write_text(f"managementId: config.test\ndata:\n  includes:\n    entries:\n      a: {ref}\n")
                with self.assertRaisesRegex(ValueError, "참조"):
                    load_game_ledger(root)
            index.write_text("managementId: config.test\ndata: {}\n")
            (root / "second.yaml").write_bytes(index.read_bytes())
            with self.assertRaisesRegex(ValueError, "중복 관리 ID"):
                load_game_ledger(root)

    def test_precision(self):
        state = {"hp": 2, "attributes": {"body": 3}}
        write_health_hundredths(state, 101, 2)
        self.assertEqual(display_health_ceiling(state), 2)
        self.assertEqual(read_health_hundredths(state), 101)
        self.assertEqual(read_attribute_hundredths(state, "body"), 300)

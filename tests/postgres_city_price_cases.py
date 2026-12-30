"""일회용 PostgreSQL 트랜잭션에서 정기 집계와 당일 추가 집계의 경계를 확인한다."""
from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_economy as economy
from app.db import apply_migrations, connect
from app.rule_errors import RuleError


class CityPriceTests(TestCase):
    def test_city_index_includes_cities_without_guilds(self):
        with patch.object(economy, "collect", return_value={
            "ledger/cities/index.yaml": "data: {includes: {cities: {sample: city.yaml}, facilities: {}}}",
        }):
            self.assertEqual(economy.registered_cities.__wrapped__(), {"sample"})

    def test_additions_freeze_prior_quotes_until_next_window(self):
        with connect() as db:
            try:
                apply_migrations(db)
                self.check_windows(db)
            finally:
                db.rollback()

    def check_windows(self, db):
        start, end = economy.window(1800000000)
        cities = {"a", "b"}
        population = dict(a=2, b=2, c=0, d=1)
        with patch.object(economy, "registered_cities", return_value=cities), \
                patch.object(economy, "database_time", return_value=start) as clock, \
                patch.object(economy, "paid_counts", side_effect=lambda _, at, ids: {
                    city: population[city] for city in ids
                }) as census:
            economy.refresh_prices(db)
            cities.add("c")
            clock.return_value = start + 30
            with self.assertRaises(RuleError):
                economy.city_rate(db, "c", start + 30)
            economy.refresh_prices(db)
            census.assert_called_with(db, start, {"c"})
            cities.add("d")
            clock.return_value = start + 60
            economy.refresh_prices(db)
            economy.refresh_prices(db)
            self.assertEqual(census.call_count, 3)
            self.assertEqual(economy.city_rate(db, "a", start + 60), 20000)
            self.assertEqual(economy.city_rate(db, "c", start + 60), 10000)
            self.assertEqual(economy.city_rate(db, "d", start + 60), 16000)
            with self.assertRaises(RuleError):
                economy.city_rate(db, "d", start + 59)
            db.execute("UPDATE game.city_price_additions SET rate=20000 WHERE city_id='c'")
            with self.assertRaises(RuleError):
                economy.city_rate(db, "c", start + 60)
            db.execute("UPDATE game.city_tax_snapshots SET city_rates='{}'")
            with self.assertRaises(RuleError):
                economy.city_rate(db, "d", start + 60)
            clock.return_value = end
            economy.refresh_prices(db)
            self.assertEqual(economy.city_rate(db, "a", end), 30000)
            self.assertEqual(economy.city_rate(db, "c", end), 10000)

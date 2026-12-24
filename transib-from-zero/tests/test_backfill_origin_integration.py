
import os
import unittest
import uuid
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from scripts import backfill_origin


class BackfillOriginIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.getenv("TEST_DATABASE_URL")
        if not database_url:
            raise unittest.SkipTest("TEST_DATABASE_URL не задан.")
        if not make_url(database_url).database.endswith("_test"):
            raise unittest.SkipTest("Интеграционные тесты разрешены только на *_test.")

        cls.engine = create_engine(database_url, pool_pre_ping=True)
        try:
            with cls.engine.connect() as connection:
                tables = set(connection.execute(text("""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                """)).scalars())

            if "culture_place" not in tables:
                raise unittest.SkipTest("В transsib_test отсутствует culture_place.")

        except SQLAlchemyError as error:
            cls.engine.dispose()
            raise unittest.SkipTest(
                f"Тестовая БД недоступна: {error}"
            ) from error

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "engine"):
            cls.engine.dispose()

    def setUp(self):
        self.connection = self.engine.connect()
        self.transaction = self.connection.begin()
        self.prefix = "origin-backfill-" + uuid.uuid4().hex[:12]

    def tearDown(self):
        self.transaction.rollback()
        self.connection.close()

    def test_origin_backfill_plan_and_write_touch_only_origin(self):
        # Временно исключаем все существующие записи с NULL origin
        # из backfill. Изменения будут отменены в tearDown().
        self.connection.execute(text("""
            UPDATE culture_place
            SET origin = CASE
                WHEN osm_id IS NOT NULL THEN 'osm'
                ELSE 'demo'
            END
            WHERE origin IS NULL
        """))

        osm_id = int(uuid.uuid4().int % 2_000_000_000) + 1

        osm_place_id = self._add_place(
            suffix="osm",
            osm_id=osm_id,
            origin=None,
            longitude=83.0,
            latitude=55.0,
        )

        demo_place_id = self._add_place(
            suffix="demo",
            osm_id=None,
            origin=None,
            longitude=83.1,
            latitude=55.1,
        )

        demo_places = [{
            "name": f"{self.prefix}-demo",
            "lon": 83.1,
            "lat": 55.1,
        }]

        plan = backfill_origin.build_backfill_plan(
            self.connection,
            demo_places,
        )

        # В изолированном наборе должны быть ровно две тестовые записи.
        self.assertEqual(
            plan.counts,
            {
                "osm": 1,
                "demo": 1,
                "unidentified": 0,
            },
        )

        # Подменяем ожидаемые количества только на время теста.
        with patch.object(
            backfill_origin,
            "EXPECTED_OSM_COUNT",
            1,
        ), patch.object(
            backfill_origin,
            "EXPECTED_DEMO_COUNT",
            1,
        ):
            applied = backfill_origin.apply_backfill_plan(
                self.connection,
                plan,
            )

        self.assertEqual(
            applied,
            {
                "osm": 1,
                "demo": 1,
            },
        )

        rows = self.connection.execute(text("""
            SELECT id, origin, classified_at, railway_distance_checked_at,
                   railway_distance_m, category, subcategory, object_class,
                   short_description, history, ai_summary
            FROM culture_place
            WHERE id IN (:osm_id, :demo_id)
            ORDER BY id
        """), {
            "osm_id": osm_place_id,
            "demo_id": demo_place_id,
        }).mappings().all()

        self.assertEqual(len(rows), 2)

        by_id = {row["id"]: row for row in rows}

        self.assertEqual(by_id[osm_place_id]["origin"], "osm")
        self.assertEqual(by_id[demo_place_id]["origin"], "demo")

        # Проверяем, что backfill изменил только origin.
        for row in rows:
            self.assertIsNone(row["classified_at"])
            self.assertIsNone(row["railway_distance_checked_at"])
            self.assertIsNone(row["railway_distance_m"])
            self.assertIsNone(row["category"])
            self.assertIsNone(row["subcategory"])
            self.assertEqual(row["object_class"], "unclassified")
            self.assertIsNone(row["short_description"])
            self.assertIsNone(row["history"])
            self.assertIsNone(row["ai_summary"])

    def _add_place(self, *, suffix, osm_id, origin, longitude, latitude):
        return self.connection.execute(text("""
            INSERT INTO culture_place (
                name, type1, type2, size_priority, geom, osm_type, osm_id,
                origin, object_class, excluded_from_map, classification_locked
            )
            VALUES (
                :name, 'human', 'monument', 1.0,
                ST_SetSRID(ST_Point(:longitude, :latitude), 4326)::geography,
                'node', :osm_id, :origin, 'unclassified', false, false
            )
            RETURNING id
        """), {
            "name": f"{self.prefix}-{suffix}",
            "longitude": longitude,
            "latitude": latitude,
            "osm_id": osm_id,
            "origin": origin,
        }).scalar_one()


if __name__ == "__main__":
    unittest.main()

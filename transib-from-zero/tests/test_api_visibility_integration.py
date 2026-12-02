import importlib
import os
import unittest
import uuid
from datetime import datetime, timezone

from fastapi import Response
from geoalchemy2.elements import WKTElement
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import models


class APIVisibilityIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_database_url = os.getenv("TEST_DATABASE_URL")
        application_database_url = os.getenv("DATABASE_URL")
        if not test_database_url or not application_database_url:
            raise unittest.SkipTest(
                "Нужны TEST_DATABASE_URL и DATABASE_URL для тестовой БД."
            )
        test_url = make_url(test_database_url)
        if not test_url.database.endswith("_test"):
            raise unittest.SkipTest("Интеграционные тесты разрешены только на *_test.")
        if make_url(application_database_url).database != test_url.database:
            raise unittest.SkipTest(
                "DATABASE_URL приложения должен указывать на ту же *_test БД."
            )

        cls.engine = create_engine(test_database_url, pool_pre_ping=True)
        try:
            with cls.engine.connect() as connection:
                tables = set(connection.execute(text("""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                """)).scalars())
            required_tables = {"culture_place", "raw_railway_points"}
            missing = required_tables - tables
            if missing:
                raise unittest.SkipTest(
                    "В тестовой БД отсутствуют таблицы: "
                    + ", ".join(sorted(missing))
                )
            cls.api = importlib.import_module("app.main")
        except SQLAlchemyError as error:
            cls.engine.dispose()
            raise unittest.SkipTest(f"Тестовая БД недоступна: {error}") from error

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "engine"):
            cls.engine.dispose()

    def setUp(self):
        self.connection = self.engine.connect()
        self.transaction = self.connection.begin()
        self.db = Session(
            bind=self.connection,
            join_transaction_mode="create_savepoint",
        )
        self.name = "api-unclassified-" + uuid.uuid4().hex[:12]

    def tearDown(self):
        self.db.close()
        self.transaction.rollback()
        self.connection.close()

    def test_api_does_not_return_row_with_null_classified_at(self):
        place = models.CulturePlace(
            name=self.name,
            type1=models.Type1.human,
            type2=models.Type2.monument,
            size_priority=1.0,
            geom=WKTElement("POINT(83 55)", srid=4326),
            origin="osm",
            category="heritage",
            subcategory="monuments_memorials",
            object_class="heritage",
            excluded_from_map=False,
            railway_distance_m=100.0,
            railway_distance_checked_at=datetime.now(timezone.utc),
            classified_at=None,
        )
        self.db.add(place)
        self.db.flush()

        response = self.api.culture_places(
            response=Response(),
            bbox="82.9,54.9,83.1,55.1",
            zoom=6,
            category=None,
            subcategory=None,
            object_class=None,
            type1=None,
            type2=None,
            limit=5000,
            db=self.db,
        )

        self.db.refresh(place)
        self.assertIsNone(place.classified_at)
        self.assertNotIn(place.id, {item.id for item in response})


if __name__ == "__main__":
    unittest.main()

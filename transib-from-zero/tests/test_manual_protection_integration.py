import csv
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import unittest
import uuid

from geoalchemy2.elements import WKTElement
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import models
from app.taxonomy import classify, load_taxonomy
from scripts.classify_places import classify_places
from scripts.enrich_osm import promote_selected_pois
from scripts.manage_places import apply_decisions_csv, apply_manual_decision


class ManualProtectionIntegrationTests(unittest.TestCase):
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
                connection.execute(text("SELECT postgis_version()"))
                tables = set(connection.execute(text("""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                """)).scalars())
            required_tables = {
                "culture_place",
                "raw_railway_points",
                "osm_pois",
                "osm_pois_near_railway",
                "classification_audit_log",
                "osm_poi_exclusion_registry",
            }
            missing_tables = required_tables - tables
            if missing_tables:
                cls.engine.dispose()
                raise unittest.SkipTest(
                    "Схема transsib_test не готова; отсутствуют таблицы: "
                    + ", ".join(sorted(missing_tables))
                )
        except SQLAlchemyError as error:
            cls.engine.dispose()
            raise unittest.SkipTest(f"Тестовая БД недоступна: {error}") from error
        cls.taxonomy = load_taxonomy()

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
        self.osm_id = int(uuid.uuid4().int % 2_000_000_000) + 1
        self.osm_id_offset = 0
        self.prefix = "manual-matrix-" + uuid.uuid4().hex[:10]

    def tearDown(self):
        self.db.close()
        self.transaction.rollback()
        self.connection.close()

    def test_18_8_a_outside_radius_overrides_locked_manual_include(self):
        place = self._add_place(
            "far-include",
            distance_m=2601,
            checked=True,
            classification_locked=True,
            excluded_from_map=False,
            category="tourism",
            subcategory="zoos",
            object_class="tourism",
            classification_evidence=[{
                "rule": "manual_include",
                "fact": "проверка границы радиуса",
                "source": "manual",
            }],
        )

        classify_places(
            self.db,
            self.taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        place = self._reload_place(place.id)

        self.assertTrue(place.classification_locked)
        self.assertTrue(place.excluded_from_map)
        self.assertEqual(place.exclusion_reason, "outside_railway_radius")

    def test_18_8_q_repeat_outside_radius_ignores_unwritable_field_differences(self):
        classified_at = datetime(2026, 1, 15, tzinfo=timezone.utc)
        place = self._add_place(
            "r001-idempotency",
            distance_m=2601,
            checked=True,
            railway_distance_m=None,
            classified_at=classified_at,
            taxonomy_version=self.taxonomy["version"],
            excluded_from_map=True,
            exclusion_reason="outside_railway_radius",
            size_priority=9.0,
            classification_evidence=[{
                "rule": "previous_decision",
                "fact": "сохранённое значение",
                "source": "test",
            }],
        )
        self.db.flush()

        first = classify_places(
            self.db,
            self.taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        persisted = self._reload_place(place.id)
        first_classified_at = persisted.classified_at
        first_evidence = persisted.classification_evidence
        first_priority = persisted.size_priority
        first_logs = self.db.execute(
            select(models.ClassificationAuditLog.id).where(
                models.ClassificationAuditLog.culture_place_id == place.id,
            )
        ).scalars().all()

        second = classify_places(
            self.db,
            self.taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        persisted = self._reload_place(place.id)
        second_logs = self.db.execute(
            select(models.ClassificationAuditLog.id).where(
                models.ClassificationAuditLog.culture_place_id == place.id,
            )
        ).scalars().all()

        self.assertEqual(first["classification_updates"], 0)
        self.assertEqual(second["classification_updates"], 0)
        self.assertEqual(first["r001_suppressed_differences"], {
            "size_priority": 1,
            "classification_evidence": 1,
        })
        self.assertEqual(second["r001_suppressed_differences"], {
            "size_priority": 1,
            "classification_evidence": 1,
        })
        self.assertEqual(persisted.classified_at, classified_at)
        self.assertEqual(persisted.classified_at, first_classified_at)
        self.assertEqual(persisted.classification_evidence, first_evidence)
        self.assertEqual(persisted.size_priority, first_priority)
        self.assertEqual(first_logs, [])
        self.assertEqual(second_logs, [])

    def test_18_8_b_manual_exclusion_survives_classification(self):
        place = self._add_place("manual-excluded")
        apply_manual_decision(
            self.db, self.taxonomy, "exclude", "node", place.osm_id,
            note="проверка ручного исключения",
        )
        self.db.flush()

        classify_places(
            self.db,
            self.taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        place = self._reload_place(place.id)

        self.assertTrue(place.excluded_from_map)
        self.assertEqual(place.exclusion_reason, "manual_exclusion")
        self.assertTrue(place.classification_locked)

    def test_18_8_c_manual_category_survives_classification(self):
        place = self._add_place("manual-category")
        apply_manual_decision(
            self.db, self.taxonomy, "set-category", "node", place.osm_id,
            subcategory_id="zoos",
            note="ручная категория",
        )
        self.db.flush()

        classify_places(
            self.db,
            self.taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        place = self._reload_place(place.id)

        self.assertEqual(place.subcategory, "zoos")
        self.assertEqual(place.category, self._category_for("zoos"))
        self.assertTrue(place.classification_locked)

    def test_18_8_d_manual_description_survives_promotion(self):
        place = self._add_place("manual-description")
        poi = self._add_poi(
            place,
            {
                "tourism": "museum",
                "name": "Новое название OSM",
                "description": "Автоматическое описание из OSM.",
            },
            selected=True,
        )
        apply_manual_decision(
            self.db, self.taxonomy, "set-description", "node", place.osm_id,
            description="Описание, подтверждённое владельцем.",
        )
        self.db.flush()

        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()
        place = self._reload_place(place.id)

        self.assertEqual(place.short_description, "Описание, подтверждённое владельцем.")
        self.assertEqual(place.description_source, "manual")
        self.assertEqual(poi.osm_id, place.osm_id)

    def test_18_8_e_taxonomy_version_does_not_silently_change_locked_decision(self):
        place = self._add_place("taxonomy-version")
        apply_manual_decision(
            self.db, self.taxonomy, "set-category", "node", place.osm_id,
            subcategory_id="zoos",
            note="сохранить ручное решение",
        )
        self.db.flush()
        prior_version = place.taxonomy_version
        new_taxonomy = deepcopy(self.taxonomy)
        new_taxonomy["version"] = "99.0"

        classify_places(
            self.db,
            new_taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        place = self._reload_place(place.id)

        self.assertEqual(place.subcategory, "zoos")
        self.assertEqual(place.taxonomy_version, prior_version)
        self.assertTrue(place.classification_locked)

    def test_18_8_f_unlock_resumes_automatic_classification(self):
        place = self._add_place("unlock")
        tags = {
            "tourism": "museum",
            "museum": "railway",
            "name": "Железнодорожный музей",
            "website": "https://museum.example",
            "ref:mkrf_museums": "123",
        }
        self._add_poi(place, tags)
        apply_manual_decision(
            self.db, self.taxonomy, "set-category", "node", place.osm_id,
            subcategory_id="zoos",
            note="временная ручная категория",
        )
        apply_manual_decision(
            self.db, self.taxonomy, "unlock", "node", place.osm_id,
        )
        expected = classify(
            {"name": place.name, "tags": tags},
            self.taxonomy,
        )
        self.db.flush()

        classify_places(
            self.db,
            self.taxonomy,
            dry_run=False,
            reports_dir=None,
            place_ids=[place.id],
        )
        place = self._reload_place(place.id)

        self.assertFalse(place.classification_locked)
        self.assertEqual(place.subcategory, expected.subcategory)
        self.assertNotEqual(place.subcategory, "zoos")

    def test_18_8_g_include_requires_subcategory_and_note(self):
        place = self._add_place("include-validation")

        with self.assertRaisesRegex(ValueError, "основание"):
            apply_manual_decision(
                self.db, self.taxonomy, "include", "node", place.osm_id,
                subcategory_id="zoos",
            )
        with self.assertRaisesRegex(ValueError, "подкатегория"):
            apply_manual_decision(
                self.db, self.taxonomy, "include", "node", place.osm_id,
                note="есть основание",
            )

        self.db.refresh(place)
        self.assertIsNone(place.subcategory)
        self.assertFalse(place.classification_locked)

    def test_18_8_h_include_rejects_non_overridable_hard_exclusion(self):
        place = self._add_place("hard-rule")
        self._add_poi(
            place,
            {"attraction": "animal", "name": "Животное в зоопарке"},
        )

        with self.assertRaisesRegex(ValueError, "zoo_animal_or_enclosure"):
            apply_manual_decision(
                self.db, self.taxonomy, "include", "node", place.osm_id,
                subcategory_id="zoos",
                note="попытка обойти жёсткое правило",
            )

        self.db.refresh(place)
        self.assertIsNone(place.subcategory)
        self.assertFalse(place.classification_locked)

    def test_18_8_i_each_manual_action_creates_an_audit_record(self):
        actions = (
            ("include", {"subcategory_id": "zoos", "note": "ручное включение"},
             "manual_include"),
            ("exclude", {"note": "ручное исключение"}, "manual_exclude"),
            ("set-category", {"subcategory_id": "zoos", "note": "ручная категория"},
             "manual_set_category"),
            ("set-description", {"description": "Описание объекта для посетителей."},
             "manual_set_description"),
            ("verify-ai-significance", {"note": "источники проверены владельцем"},
             "manual_verify_ai_significance"),
            ("unverify-ai-significance", {"note": "подтверждение снято владельцем"},
             "manual_unverify_ai_significance"),
            ("unlock", {}, "manual_unlock"),
        )
        observed = []
        for index, (action, kwargs, expected_action) in enumerate(actions):
            with self.subTest(action=action):
                place = self._add_place(f"audit-{index}")
                if action == "verify-ai-significance":
                    place.ai_summary = "Описание с проверенными источниками."
                    place.ai_summary_sources = [{
                        "url": "https://example.org/source",
                        "title": "Источник",
                        "publisher": "Издатель",
                        "accessed_at": "2026-01-01",
                    }]
                    self.db.flush()
                apply_manual_decision(
                    self.db, self.taxonomy, action, "node", place.osm_id, **kwargs,
                )
                self.db.flush()
                actual = self.db.execute(
                    select(models.ClassificationAuditLog.action).where(
                        models.ClassificationAuditLog.osm_type == "node",
                        models.ClassificationAuditLog.osm_id == place.osm_id,
                        models.ClassificationAuditLog.actor == "manual",
                    )
                ).scalars().all()
                self.assertEqual(actual, [expected_action])
                observed.append(actual[0])

        self.assertEqual(len(observed), len(actions))

    def test_18_8_k_apply_decisions_rolls_back_all_rows_on_error(self):
        first = self._add_place("csv-first")
        second = self._add_place("csv-second")
        self.db.flush()
        self.db.commit()
        place_ids = [first.id, second.id]
        osm_ids = [first.osm_id, second.osm_id]
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "decisions.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(["osm_type", "osm_id", "action", "subcategory", "note"])
                writer.writerow(["node", first.osm_id, "set-category", "zoos", "валидно"])
                writer.writerow(["node", second.osm_id, "set-category", "unknown", "ошибка"])

            with self.assertRaisesRegex(ValueError, "строк. 3"):
                apply_decisions_csv(
                    self.db, self.taxonomy, csv_path, dry_run=False,
                )
            self.db.rollback()

        persisted = self.db.execute(
            select(models.CulturePlace).where(
                models.CulturePlace.id.in_(place_ids)
            ).order_by(models.CulturePlace.id)
        ).scalars().all()
        self.assertEqual(len(persisted), 2)
        self.assertTrue(all(place.subcategory is None for place in persisted))
        logs = self.db.execute(
            select(models.ClassificationAuditLog.id).where(
                models.ClassificationAuditLog.osm_id.in_(osm_ids),
                models.ClassificationAuditLog.actor == "manual",
            )
        ).scalars().all()
        self.assertEqual(logs, [])

    def test_18_8_l_first_hard_exclusion_creates_one_active_registry_record(self):
        poi = self._add_hard_excluded_poi()

        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()

        records = self.db.execute(
            select(models.OSMPOIExclusionRegistry).where(
                models.OSMPOIExclusionRegistry.osm_poi_id == poi.id,
                models.OSMPOIExclusionRegistry.is_active.is_(True),
            )
        ).scalars().all()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].rule_id, "path_or_road")

    def test_18_8_m_repeat_hard_exclusion_does_not_update_or_add_audit(self):
        poi = self._add_hard_excluded_poi()
        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()
        registry = self.db.execute(
            select(models.OSMPOIExclusionRegistry).where(
                models.OSMPOIExclusionRegistry.osm_poi_id == poi.id,
            )
        ).scalar_one()
        prior_ctid = self._ctid("osm_poi_exclusion_registry", registry.id)
        prior_evaluated = registry.last_evaluated_at
        prior_logs = self._exclusion_log_count(poi.osm_id)

        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()

        self.assertEqual(self._ctid("osm_poi_exclusion_registry", registry.id), prior_ctid)
        self.assertEqual(registry.last_evaluated_at, prior_evaluated)
        self.assertEqual(self._exclusion_log_count(poi.osm_id), prior_logs)

    def test_18_8_n_resolving_hard_exclusion_deactivates_registry_and_logs(self):
        poi = self._add_hard_excluded_poi()
        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()
        registry = self.db.execute(
            select(models.OSMPOIExclusionRegistry).where(
                models.OSMPOIExclusionRegistry.osm_poi_id == poi.id,
            )
        ).scalar_one()

        poi.tags = {
            "tourism": "museum",
            "name": "Музей",
            "museum": "railway",
            "website": "https://museum.example",
            "ref:mkrf_museums": "123",
        }
        self.db.flush()
        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()

        self.assertFalse(registry.is_active)
        self.assertIsNotNone(registry.resolved_at)
        self.assertEqual(
            self._exclusion_actions(poi.osm_id),
            ["auto_exclude_candidate", "auto_resolve_candidate_exclusion"],
        )

    def test_18_8_o_taxonomy_version_change_updates_registry_and_logs_transition(self):
        poi = self._add_hard_excluded_poi()
        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()
        registry = self.db.execute(
            select(models.OSMPOIExclusionRegistry).where(
                models.OSMPOIExclusionRegistry.osm_poi_id == poi.id,
            )
        ).scalar_one()
        prior_version = registry.taxonomy_version
        updated_taxonomy = deepcopy(self.taxonomy)
        updated_taxonomy["version"] = "99.0"

        promote_selected_pois(self.db, updated_taxonomy)
        self.db.flush()

        self.assertEqual(registry.taxonomy_version, "99.0")
        logs = self.db.execute(
            select(models.ClassificationAuditLog.old_value,
                   models.ClassificationAuditLog.new_value)
            .where(
                models.ClassificationAuditLog.osm_id == poi.osm_id,
                models.ClassificationAuditLog.action == "auto_exclude_candidate",
            )
            .order_by(models.ClassificationAuditLog.id)
        ).all()
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[1].old_value["taxonomy_version"], prior_version)
        self.assertEqual(logs[1].new_value["taxonomy_version"], "99.0")

    def test_18_8_p_hard_exclusion_does_not_delete_source_osm_poi(self):
        poi = self._add_hard_excluded_poi()

        promote_selected_pois(self.db, self.taxonomy)
        self.db.flush()

        persisted = self.db.execute(
            select(models.OSMPOI).where(models.OSMPOI.id == poi.id)
        ).scalar_one_or_none()
        self.assertIsNotNone(persisted)

    def _add_place(self, suffix, *, distance_m=100, checked=True, **overrides):
        self._add_railway()
        osm_id = self._new_osm_id()
        geom_wkt = self.db.execute(
            text("""
                SELECT ST_AsText(
                    ST_Project(
                        ST_SetSRID(ST_Point(10, 10), 4326)::geography,
                        :distance_m,
                        pi() / 2
                    )::geometry
                )
            """),
            {"distance_m": distance_m},
        ).scalar_one()
        values = {
            "name": f"{self.prefix}-{suffix}",
            "type1": models.Type1.human,
            "type2": models.Type2.monument,
            "osm_type": "node",
            "osm_id": osm_id,
            "origin": "osm",
            "size_priority": 1.0,
            "railway_distance_m": distance_m if checked else None,
            "railway_distance_checked_at": datetime.now(timezone.utc) if checked else None,
            "geom": WKTElement(geom_wkt, srid=4326),
        }
        values.update(overrides)
        place = models.CulturePlace(**values)
        self.db.add(place)
        self.db.flush()
        return place

    def _reload_place(self, place_id):
        return self.db.execute(
            select(models.CulturePlace).where(models.CulturePlace.id == place_id)
        ).scalar_one()

    def _add_railway(self):
        self.db.add(models.RawRailwayPoint(
            geom=WKTElement("POINT(10 10)", srid=4326),
            track_id=uuid.uuid4().hex[:32],
            km=1,
            measure=0.0,
        ))
        self.db.flush()

    def _add_poi(self, place, tags, *, selected=False):
        poi = models.OSMPOI(
            osm_type=place.osm_type,
            osm_id=place.osm_id,
            name=tags.get("name"),
            tags=tags,
            geom=WKTElement("POINT(10 10)", srid=4326),
        )
        self.db.add(poi)
        self.db.flush()
        if selected:
            self.db.add(models.OSMPOINearRailway(osm_poi_id=poi.id))
            self.db.flush()
        return poi

    def _add_hard_excluded_poi(self):
        osm_id = self._new_osm_id()
        poi = models.OSMPOI(
            osm_type="way",
            osm_id=osm_id,
            name="Пешеходная дорожка",
            tags={"highway": "footway", "name": "Пешеходная дорожка"},
            geom=WKTElement("POINT(10 10)", srid=4326),
        )
        self.db.add(poi)
        self.db.flush()
        self.db.add(models.OSMPOINearRailway(osm_poi_id=poi.id))
        self.db.flush()
        return poi

    def _new_osm_id(self):
        osm_id = self.osm_id + self.osm_id_offset
        self.osm_id_offset += 1
        return osm_id

    def _category_for(self, subcategory_id):
        return next(
            category["id"]
            for category in self.taxonomy["categories"]
            if any(
                subcategory["id"] == subcategory_id
                for subcategory in category["subcategories"]
            )
        )

    def _ctid(self, table_name, row_id):
        return self.db.execute(
            text(f"SELECT ctid::text FROM {table_name} WHERE id = :row_id"),
            {"row_id": row_id},
        ).scalar_one()

    def _exclusion_log_count(self, osm_id):
        logs = self.db.execute(
            select(models.ClassificationAuditLog.id).where(
                models.ClassificationAuditLog.osm_id == osm_id,
                models.ClassificationAuditLog.actor == "import",
            )
        ).scalars().all()
        return len(logs)

    def _exclusion_actions(self, osm_id):
        return self.db.execute(
            select(models.ClassificationAuditLog.action)
            .where(
                models.ClassificationAuditLog.osm_id == osm_id,
                models.ClassificationAuditLog.actor == "import",
            )
            .order_by(models.ClassificationAuditLog.id)
        ).scalars().all()


if __name__ == "__main__":
    unittest.main()

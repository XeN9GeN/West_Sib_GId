import unittest

from sqlalchemy.dialects import postgresql

from scripts.backfill_origin import (
    EXPECTED_DEMO_COUNT,
    EXPECTED_OSM_COUNT,
    OriginBackfillPlan,
    apply_backfill_plan,
    validate_backfill_plan,
)


class _UpdateConnection:
    def __init__(self):
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        rowcount = EXPECTED_OSM_COUNT if len(self.statements) == 1 else EXPECTED_DEMO_COUNT
        return type("Result", (), {"rowcount": rowcount})()


class BackfillOriginTests(unittest.TestCase):
    def _expected_plan(self):
        return OriginBackfillPlan(
            osm_ids=tuple(range(EXPECTED_OSM_COUNT)),
            demo_ids=tuple(range(EXPECTED_OSM_COUNT, EXPECTED_OSM_COUNT + EXPECTED_DEMO_COUNT)),
            unidentified_count=0,
        )

    def test_plan_requires_expected_osm_demo_and_no_unidentified_rows(self):
        validate_backfill_plan(self._expected_plan())
        for plan in (
            OriginBackfillPlan((), self._expected_plan().demo_ids, 0),
            OriginBackfillPlan(self._expected_plan().osm_ids, (), 0),
            OriginBackfillPlan(self._expected_plan().osm_ids,
                               self._expected_plan().demo_ids, 1),
        ):
            with self.subTest(counts=plan.counts):
                with self.assertRaisesRegex(ValueError, "запись отменена"):
                    validate_backfill_plan(plan)

    def test_apply_updates_only_origin_and_rejects_mismatched_counts_first(self):
        connection = _UpdateConnection()

        applied = apply_backfill_plan(connection, self._expected_plan())

        self.assertEqual(applied, {
            "osm": EXPECTED_OSM_COUNT,
            "demo": EXPECTED_DEMO_COUNT,
        })
        self.assertEqual(len(connection.statements), 2)
        for statement in connection.statements:
            sql = str(statement.compile(dialect=postgresql.dialect()))
            self.assertIn(" SET origin=", sql)
            self.assertNotIn("classified_at", sql)
            self.assertNotIn("railway_distance", sql)
            self.assertNotIn("short_description", sql)

        mismatch_connection = _UpdateConnection()
        with self.assertRaises(ValueError):
            apply_backfill_plan(
                mismatch_connection,
                OriginBackfillPlan((), (), 1),
            )
        self.assertEqual(mismatch_connection.statements, [])


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from scripts import audit_map_quality


class _AuditResult:
    def __init__(self, rows=(), scalar=1):
        self._rows = rows
        self._scalar = scalar

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def scalar_one(self):
        return self._scalar


class _TaxonomyAuditConnection:
    def __init__(self, visible_rows=(), registry_rows=()):
        self.visible_rows = visible_rows
        self.registry_rows = registry_rows
        self.visible_query = ""

    def execute(self, statement, parameters=None):
        sql = str(statement)
        if "SELECT id, name, category, subcategory, object_class" in sql:
            self.visible_query = sql
            return _AuditResult(self.visible_rows)
        if "SELECT rule_id, exclusion_reason" in sql:
            return _AuditResult(self.registry_rows)
        return _AuditResult(scalar=1)


class AuditMapQualityTests(unittest.TestCase):
    def test_demo_finding_has_zero_only_at_exact_count(self):
        finding_missing = audit_map_quality.AuditFinding(
            "18.9 Число demo-строк",
            39,
        )
        finding_exact = audit_map_quality.AuditFinding(
            "18.9 Число demo-строк",
            0,
        )

        self.assertNotEqual(finding_missing.count, 0)
        self.assertEqual(finding_exact.count, 0)

    def test_report_marks_archive_diff_and_manual_checks(self):
        findings = [
            audit_map_quality.AuditFinding("18.1 Радиус 2500 м", 0),
            audit_map_quality.AuditFinding("18.2 Исключённые без причины", 2),
        ]
        taxonomy = {"version": "1.0"}
        with patch.object(audit_map_quality, "_git_archive_check",
                          return_value=""):
            report = audit_map_quality.render_report(
                findings,
                taxonomy,
                ["18.3 Проверить API для zoom."],
            )

        self.assertIn("Автоматические нарушения: **1**", report)
        self.assertIn("Изменений `archive/` по git diff: нет.", report)
        self.assertIn("18.3 Проверить API для zoom.", report)

    def test_archive_check_targets_repository_paths(self):
        with patch.object(audit_map_quality.subprocess, "run") as run_mock:
            run_mock.return_value.stdout = ""
            audit_map_quality._git_archive_check()

        arguments = run_mock.call_args.args[0]
        self.assertIn("archive/", arguments)
        self.assertIn("transib-from-zero/archive/", arguments)

    def test_archive_check_handles_missing_git_executable(self):
        with patch.object(
            audit_map_quality.subprocess,
            "run",
            side_effect=FileNotFoundError,
        ):
            result = audit_map_quality._git_archive_check()

        self.assertIn("Не проверено", result)

    def test_report_is_markdown_and_contains_manual_sections(self):
        report = audit_map_quality.render_report(
            [],
            {"version": "1.0"},
            ["18.8 Интеграционная матрица ручных решений."],
        )
        self.assertIn("# Отчёт о качестве карты", report)
        self.assertIn("## Требуют ручной проверки", report)
        self.assertIn("18.8 Интеграционная матрица", report)

    def test_taxonomy_audit_detects_visible_unclassified_and_missing_taxonomy(self):
        connection = _TaxonomyAuditConnection(visible_rows=[{
            "id": 10,
            "name": "Объект без таксономии",
            "category": None,
            "subcategory": None,
            "object_class": "unclassified",
            "excluded_from_map": False,
            "exclusion_reason": None,
            "type2": "monument",
        }])
        taxonomy = {
            "categories": [{
                "id": "heritage",
                "subcategories": [{"id": "monuments"}],
            }],
            "exclude_rules": [],
            "exclusion_reasons": {},
        }

        findings = audit_map_quality.run_taxonomy_audit(connection, taxonomy)
        counts = {finding.criterion: finding.count for finding in findings}

        self.assertEqual(counts["18.4 Видимый unclassified"], 1)
        self.assertEqual(counts["18.4 Видимая обычная строка без category"], 1)
        self.assertEqual(counts["18.4 Видимая обычная строка без subcategory"], 1)
        self.assertNotIn("object_class <> 'unclassified'", connection.visible_query)
        self.assertNotIn("category IS NOT NULL", connection.visible_query)
        self.assertNotIn("subcategory IS NOT NULL", connection.visible_query)

    def test_registry_rule_id_must_be_a_yaml_rule_id(self):
        connection = _TaxonomyAuditConnection(registry_rows=[{
            "rule_id": "valid-reason",
            "exclusion_reason": "valid-reason",
        }])
        taxonomy = {
            "categories": [],
            "exclude_rules": [{"id": "yaml-rule"}],
            "exclusion_reasons": {"valid-reason": "Описание"},
        }

        findings = audit_map_quality.run_taxonomy_audit(connection, taxonomy)

        self.assertEqual(findings[-1].criterion, "18.2 Правила реестра есть в YAML")
        self.assertEqual(findings[-1].count, 1)

    def test_registry_required_text_fields_reject_null_empty_and_whitespace(self):
        for field in ("rule_id", "exclusion_reason", "taxonomy_version"):
            for value in (None, "", "   "):
                with self.subTest(field=field, value=value):
                    row = {
                        "rule_id": "yaml-rule",
                        "exclusion_reason": "valid-reason",
                        "taxonomy_version": "1.0",
                    }
                    row[field] = value
                    self.assertIn(
                        field,
                        audit_map_quality._missing_registry_fields(row),
                    )


if __name__ == "__main__":
    unittest.main()

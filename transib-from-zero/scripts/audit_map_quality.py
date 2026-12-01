"""Читающий аудит качества карты по критериям раздела 18."""

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import subprocess

from sqlalchemy import create_engine, text

from app.database import engine
from app.taxonomy import load_taxonomy


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = PROJECT_ROOT.parent
DEFAULT_REPORT = PROJECT_ROOT / "data" / "reports" / "map_quality_audit.md"


@dataclass(frozen=True)
class AuditFinding:
    criterion: str
    count: int
    details: tuple[str, ...] = ()


def _rows(connection, statement, parameters=None):
    return connection.execute(text(statement), parameters or {}).mappings().all()


def _visible_condition_sql():
    return """
        WHERE excluded_from_map = false
          AND classified_at IS NOT NULL
          AND railway_distance_checked_at IS NOT NULL
          AND railway_distance_m IS NOT NULL
    """


def _map_taxonomy_visibility_sql():
    return """
          AND (
              origin = 'demo'
              OR (
                  category IS NOT NULL
                  AND subcategory IS NOT NULL
                  AND object_class <> 'unclassified'
              )
          )
    """


def _missing_registry_fields(row):
    return tuple(
        field
        for field in ("rule_id", "exclusion_reason", "taxonomy_version")
        if not str(row[field] or "").strip()
    )


def _visible_taxonomy_findings(places, taxonomy):
    subcategory_categories = {
        subcategory["id"]: category["id"]
        for category in taxonomy["categories"]
        for subcategory in category["subcategories"]
    }

    missing_category = []
    missing_subcategory = []
    invalid_subcategory = []
    category_mismatch = []
    unclassified = []
    for place in places:
        category = place["category"]
        subcategory = place["subcategory"]
        if not category or not str(category).strip():
            missing_category.append(f"{place['id']}: {place['name']}")
        if not subcategory or not str(subcategory).strip():
            missing_subcategory.append(f"{place['id']}: {place['name']}")
        elif subcategory not in subcategory_categories:
            invalid_subcategory.append(
                f"{place['id']}: subcategory={subcategory}"
            )
        elif category != subcategory_categories[subcategory]:
            category_mismatch.append(
                f"{place['id']}: category={category}, "
                f"subcategory={subcategory}"
            )
        if place["object_class"] == "unclassified":
            unclassified.append(f"{place['id']}: {place['name']}")

    return [
        AuditFinding("18.4 Видимая обычная строка без category",
                     len(missing_category), tuple(missing_category)),
        AuditFinding("18.4 Видимая обычная строка без subcategory",
                     len(missing_subcategory), tuple(missing_subcategory)),
        AuditFinding("18.4 Подкатегория вне YAML",
                     len(invalid_subcategory), tuple(invalid_subcategory)),
        AuditFinding("18.4 Несовпадение категории и подкатегории",
                     len(category_mismatch), tuple(category_mismatch)),
        AuditFinding("18.4 Видимый unclassified",
                     len(unclassified), tuple(unclassified)),
    ]


def run_sql_audit(connection):
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    findings = []

    radius = _rows(connection, f"""
        SELECT id, name
        FROM culture_place
        {_visible_condition_sql()}
          AND NOT EXISTS (
              SELECT 1
              FROM raw_railway_points r
              WHERE ST_DWithin(culture_place.geom, r.geom::geography, 2500)
          )
        ORDER BY id
    """)
    findings.append(AuditFinding("18.1 Радиус 2500 м", len(radius),
                                tuple(f"{row['id']}: {row['name']}" for row in radius)))

    invisible = _rows(connection, """
        SELECT id, name
        FROM culture_place
        WHERE classified_at IS NULL OR railway_distance_checked_at IS NULL
        ORDER BY id
    """)
    findings.append(AuditFinding("18.1b Невидимость до классификации", len(invisible),
                                tuple(f"{row['id']}: {row['name']}" for row in invisible)))

    excluded_without_reason = _rows(connection, """
        SELECT id, name
        FROM culture_place
        WHERE excluded_from_map = true AND exclusion_reason IS NULL
        ORDER BY id
    """)
    findings.append(AuditFinding("18.2 Исключённые без причины", len(excluded_without_reason),
                                tuple(f"{row['id']}: {row['name']}" for row in excluded_without_reason)))

    registry_rows = _rows(connection, """
        SELECT e.id, e.osm_poi_id, e.rule_id, e.exclusion_reason,
               e.taxonomy_version, p.id AS linked_poi_id
        FROM osm_poi_exclusion_registry e
        LEFT JOIN osm_pois p ON p.id = e.osm_poi_id
        WHERE e.is_active = true
        ORDER BY e.id
    """)
    registry = [
        row for row in registry_rows
        if row["linked_poi_id"] is None or _missing_registry_fields(row)
    ]
    findings.append(AuditFinding("18.2 Реестр жёстких исключений", len(registry),
                                tuple(f"{row['id']}: osm_poi_id={row['osm_poi_id']}" for row in registry)))

    duplicate_registry = _rows(connection, """
        SELECT osm_poi_id, COUNT(*) AS active_count
        FROM osm_poi_exclusion_registry
        WHERE is_active = true
        GROUP BY osm_poi_id
        HAVING COUNT(*) > 1
        ORDER BY osm_poi_id
    """)
    findings.append(AuditFinding("18.2 Активные дубликаты реестра",
                                len(duplicate_registry),
                                tuple(f"osm_poi_id={row['osm_poi_id']}: "
                                      f"{row['active_count']} записей"
                                      for row in duplicate_registry)))

    monument_without_subcategory = _rows(connection, f"""
        SELECT id, name
        FROM culture_place
        {_visible_condition_sql()}
          AND type2::text = 'monument'
          AND subcategory IS NULL
        ORDER BY id
    """)
    findings.append(AuditFinding("18.4 Видимый monument без подкатегории",
                                len(monument_without_subcategory),
                                tuple(f"{row['id']}: {row['name']}" for row in monument_without_subcategory)))

    low_zoom_description = _rows(connection, """
        SELECT id, name
        FROM culture_place
        WHERE excluded_from_map = false
          AND classified_at IS NOT NULL
          AND railway_distance_checked_at IS NOT NULL
          AND effective_description_source IS NOT NULL
          AND effective_description_source NOT IN ('history', 'short_description', 'ai_summary')
        ORDER BY id
    """)
    findings.append(AuditFinding("18.3 Неизвестный источник effective_description",
                                len(low_zoom_description),
                                tuple(f"{row['id']}: {row['name']}" for row in low_zoom_description)))

    demo_outside = _rows(connection, """
        SELECT id, name
        FROM culture_place
        WHERE origin = 'demo'
          AND excluded_from_map = false
          AND classified_at IS NOT NULL
          AND railway_distance_checked_at IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM raw_railway_points r
              WHERE ST_DWithin(culture_place.geom, r.geom::geography, 2500)
          )
        ORDER BY id
    """)
    findings.append(AuditFinding("18.9 Demo вне радиуса", len(demo_outside),
                                tuple(f"{row['id']}: {row['name']}" for row in demo_outside)))

    demo_count = connection.execute(text("""
        SELECT COUNT(*) FROM culture_place WHERE origin = 'demo'
    """)).scalar_one()
    findings.append(AuditFinding(
        "18.9 Число demo-строк",
        0 if demo_count == 40 else abs(40 - demo_count),
        (f"Ожидается 40, найдено {demo_count}.",),
    ))

    invalid_origin = connection.execute(text("""
        SELECT COUNT(*)
        FROM culture_place
        WHERE origin IS NULL OR origin NOT IN ('osm', 'manual', 'demo')
    """)).scalar_one()
    findings.append(AuditFinding(
        "18.4/18.9 Отсутствующий или неизвестный origin",
        invalid_origin,
    ))

    pending_visible = _rows(connection, f"""
        SELECT id, name
        FROM culture_place
        {_visible_condition_sql()}
        {_map_taxonomy_visibility_sql()}
          AND exclusion_reason = 'pending_review'
        ORDER BY id
        LIMIT 100
    """)
    findings.append(AuditFinding("18.9 pending_review в публичном наборе видимости",
                                len(pending_visible),
                                tuple(f"{row['id']}: {row['name']}" for row in pending_visible)))

    return findings


def run_taxonomy_audit(connection, taxonomy):
    findings = []
    visible_regular = _rows(connection, """
        SELECT id, name, category, subcategory, object_class, excluded_from_map,
               exclusion_reason, type2::text AS type2
        FROM culture_place
        WHERE excluded_from_map = false
          AND classified_at IS NOT NULL
          AND railway_distance_checked_at IS NOT NULL
          AND railway_distance_m IS NOT NULL
          AND origin IN ('osm', 'manual')
        ORDER BY id
    """)
    findings.extend(_visible_taxonomy_findings(visible_regular, taxonomy))
    category_count = connection.execute(text("""
        SELECT COUNT(*) FROM culture_place
        WHERE category = 'railway_heritage'
    """)).scalar_one()
    museum_count = connection.execute(text("""
        SELECT COUNT(*) FROM culture_place
        WHERE subcategory = 'railway_museums'
    """)).scalar_one()
    findings.append(AuditFinding("18.4 Наличие railway_heritage",
                                0 if category_count > 0 else 1))
    findings.append(AuditFinding("18.4 Наличие railway_museums",
                                0 if museum_count > 0 else 1,
                                (("Найдено railway_museums после этапа 3."
                                  if museum_count else
                                  "railway_museums отсутствует после этапа 3; "
                                  "нужно объяснить причину."),
                                 f"Число строк: {museum_count}")))

    rule_ids = {rule["id"] for rule in taxonomy["exclude_rules"]}
    registry_rows = _rows(connection, """
        SELECT rule_id, exclusion_reason
        FROM osm_poi_exclusion_registry
        WHERE is_active = true
    """)
    invalid_registry = [
        f"{row['rule_id']}: {row['exclusion_reason']}"
        for row in registry_rows
        if row["rule_id"] not in rule_ids
        or row["exclusion_reason"] not in taxonomy["exclusion_reasons"]
    ]
    findings.append(AuditFinding("18.2 Правила реестра есть в YAML",
                                len(invalid_registry),
                                tuple(invalid_registry)))

    return findings


def _pending_report_finding(connection):
    pending_ids = {
        row[0]
        for row in connection.execute(text("""
            SELECT id FROM culture_place
            WHERE exclusion_reason = 'pending_review'
        """)).all()
    }
    report_path = PROJECT_ROOT / "data" / "reports" / "classification_review.csv"
    if not report_path.is_file():
        return AuditFinding(
            "18.9 pending_review в CSV-отчёте",
            len(pending_ids) or 1,
            (f"Файл отсутствует: {report_path}",),
        )

    with report_path.open("r", encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    reported_ids = {
        int(row["culture_place_id"])
        for row in rows
        if row.get("culture_place_id", "").isdigit()
    }
    missing_ids = sorted(pending_ids - reported_ids)
    return AuditFinding(
        "18.9 pending_review в CSV-отчёте",
        len(missing_ids),
        tuple(str(place_id) for place_id in missing_ids[:20]),
    )


def _git_archive_check():
    try:
        completed = subprocess.run(
            ["git", "diff", "--stat", "--", "transib-from-zero/archive/", "archive/"],
            cwd=str(REPOSITORY_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "Не проверено: в текущей среде недоступен git-репозиторий."
    if completed.returncode != 0:
        return "Не проверено: в текущей среде недоступен git-репозиторий."
    return completed.stdout.strip()


def render_report(findings, taxonomy, manual_status):
    lines = [
        "# Отчёт о качестве карты — приёмка этапа 6",
        "",
        f"Дата: {datetime.now(timezone.utc).isoformat()}",
        f"Версия таксономии: {taxonomy['version']}",
        "",
        "## Автоматические SQL-проверки",
        "",
        "| Критерий | Нарушений | Детали |",
        "|---|---:|---|",
    ]
    for finding in findings:
        details = "<br>".join(finding.details[:20]) if finding.details else "—"
        details = details.replace("|", r"\|")
        lines.append(
            f"| {finding.criterion} | {finding.count} | "
            f"{details} |"
        )

    git_archive_diff = _git_archive_check()
    lines.extend([
        "",
        "## 18.6 Архив",
        "",
        "- Изменений `archive/` по git diff: "
        f"{'нет' if not git_archive_diff else git_archive_diff}.",
        "- Контрактный тест `test_archive_contract.py` включён в unit-набор.",
        "- Запуск архивных тестов не является критерием при отсутствии подтверждённой тестовой среды.",
        "",
        "## Требуют ручной проверки или рабочей БД/API",
        "",
    ])
    for item in manual_status:
        lines.append(f"- {item}")

    violations = sum(1 for finding in findings if finding.count != 0)
    lines.extend([
        "",
        "## Итог",
        "",
        f"Автоматические нарушения: **{violations}**.",
        "",
    ])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Аудит SQL-критериев качества карты по разделу 18."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_REPORT,
        help="Файл Markdown-отчёта.",
    )
    args = parser.parse_args(argv)

    taxonomy = load_taxonomy()
    audit_engine = create_engine(
        engine.url,
        connect_args={"connect_timeout": 5},
    )
    findings = []
    try:
        with audit_engine.connect() as connection:
            findings.extend(run_sql_audit(connection))
            findings.extend(run_taxonomy_audit(connection, taxonomy))
            findings.append(_pending_report_finding(connection))
    finally:
        audit_engine.dispose()

    manual_status = [
        "18.3 Проверить API для zoom 7, 8, 10, 11, 12, 13, 22 и границ priority_tiers.",
        "18.5 Повторный прогон enrich_osm + classify_places требует снимка до/после.",
        "18.7 Выполнить ручной чек-лист 11.8 и проверить контракт API.",
        "18.8 Интеграционная матрица ручных решений должна выполняться на transsib_test.",
        "18.9 Проверить исходные 40 demo-строк и наличие pending_review в CSV ручной проверки.",
    ]
    report = render_report(findings, taxonomy, manual_status)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")

    violations = sum(finding.count != 0 for finding in findings)
    print(f"Отчёт аудита сохранён: {args.output}")
    print(f"Автоматические нарушения: {violations}.")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())

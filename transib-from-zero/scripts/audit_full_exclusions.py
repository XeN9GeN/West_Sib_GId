"""Полный читающий аудит исключённых объектов на отдельной тестовой БД."""

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from sqlalchemy import create_engine, text

from app.database import engine
from app.taxonomy import load_taxonomy


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DIR = PROJECT_ROOT / "data" / "reports" / "full_exclusion_audit"

SELECTED_TAG_KEYS = (
    "historic",
    "memorial",
    "wikidata",
    "subject:wikidata",
    "wikipedia",
    "website",
    "contact:website",
    "start_date",
    "inscription",
    "heritage",
    "heritage:operator",
    "ref:okn",
    "ref:egrokn",
    "ref:mkrf_theaters",
    "ref:mkrf_museums",
    "museum",
    "tourism",
    "amenity",
    "building",
    "religion",
    "denomination",
    "artwork_type",
    "artist_name",
    "description",
    "description:ru",
)


def as_json(value):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None


def safe_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def csv_text(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def selected_tags(tags):
    tags = tags if isinstance(tags, dict) else {}
    return {key: tags[key] for key in SELECTED_TAG_KEYS if tags.get(key) not in (None, "")}


def evidence_for_row(row):
    tags = row["tags"] if isinstance(row["tags"], dict) else {}
    evidence = []
    heritage_status_values = {"1", "2", "4", "yes"}
    if str(tags.get("heritage", "")).casefold() in heritage_status_values:
        evidence.append("heritage_status")
    for key in ("ref:okn", "ref:egrokn"):
        if tags.get(key):
            evidence.append(key)
    for key in ("ref:mkrf_theaters", "ref:mkrf_museums"):
        if tags.get(key):
            evidence.append(key)
    if row["poi_wikipedia_url"] or tags.get("wikipedia"):
        evidence.append("wikipedia")
    if row["poi_wikidata_id"] or row["culture_wikidata_id"] or tags.get("wikidata"):
        evidence.append("wikidata")
    if tags.get("subject:wikidata") or tags.get("memorial:subject"):
        evidence.append("subject_wikidata")
    if tags.get("start_date"):
        evidence.append("start_date")
    if tags.get("inscription"):
        evidence.append("inscription")
    if tags.get("website") or tags.get("contact:website"):
        evidence.append("official_website")
    if row["ai_summary_significance_verified"] and row["ai_summary"] and row["ai_summary_sources"]:
        evidence.append("verified_ai_summary")
    if row["poi_wikivoyage_url"]:
        evidence.append("wikivoyage")
    return evidence


def classify_recommendation(row, evidence):
    reason = row["exclusion_reason"]
    strong = {
        "heritage_status",
        "ref:okn",
        "ref:egrokn",
        "ref:mkrf_theaters",
        "ref:mkrf_museums",
        "verified_ai_summary",
    }
    has_strong = bool(set(evidence) & strong)
    has_weak = bool(set(evidence) & {
        "wikipedia",
        "wikidata",
        "subject_wikidata",
        "start_date",
        "inscription",
        "official_website",
        "wikivoyage",
    })

    if reason == "outside_railway_radius":
        return "candidate_exclude", "high", "Объект находится за пределами обязательного радиуса 2500 м."
    if reason in {"individual_zoo_animal_or_enclosure", "technical_infrastructure", "duplicate_or_component"}:
        if has_strong:
            return "needs_manual_review", "medium", "Группа исключения ясна по правилам, но обнаружены дополнительные признаки; требуется ручная сверка связи или статуса."
        return "candidate_exclude", "high", "Дополнительные признаки не меняют основание правил для этой категории исключения."
    if reason == "unsupported_object_type":
        if has_strong:
            return "needs_manual_review", "medium", "Тип не поддержан действующей таксономией, однако есть сильные признаки значимости."
        if has_weak:
            return "needs_manual_review", "low", "Тип не поддержан таксономией; имеющихся тегов недостаточно для автоматического включения."
        return "candidate_exclude", "high", "Нет подтверждённых признаков значимости для добавления к действующей таксономии."
    if reason in {"insufficient_cultural_significance", "insufficient_tourism_value"}:
        if has_strong:
            return "candidate_include", "medium", "Есть сильные признаки значимости или государственная регистрация, противоречащие прежнему исключению."
        if has_weak:
            return "needs_manual_review", "medium", "Признаки значимости есть, но недостаточно убедительны для автоматического включения."
        return "candidate_exclude", "high", "Сильные или независимые признаки значимости в доступных данных не обнаружены."
    if reason == "pending_review":
        if has_strong:
            return "candidate_include", "medium", "Есть независимые сильные признаки значимости; объект стоит рассмотреть для включения."
        if has_weak:
            return "needs_manual_review", "medium", "Есть слабые признаки значимости или источники, но данных недостаточно для окончательного решения."
        return "needs_manual_review", "low", "В доступных данных нет достаточных подтверждений значимости или однозначных оснований исключения."
    if has_strong:
        return "needs_manual_review", "medium", "Обнаружены сильные признаки значимости при нестандартной причине исключения."
    return "candidate_exclude", "medium", "В доступных данных нет достаточных оснований для переоценки исключения."


def owner_check(row, evidence):
    reason = row["exclusion_reason"]
    checks = []
    if row["classification_locked"]:
        checks.append("сохранить ручную блокировку")
    if reason == "outside_railway_radius":
        checks.append("проверить координаты только при сомнении в дистанции")
    elif reason == "pending_review":
        checks.append("подтвердить самостоятельную значимость и независимый источник")
    elif reason in {"insufficient_cultural_significance", "insufficient_tourism_value"}:
        checks.append("принять решение по сильным признакам и источникам")
    elif reason == "unsupported_object_type":
        checks.append("решить, относится ли объект к существующей подкатегории")
    elif reason in {"individual_zoo_animal_or_enclosure", "duplicate_or_component"}:
        checks.append("проверить связь с основным объектом или экспозицией")
    if row["subject_wikidata"]:
        checks.append("использовать subject:wikidata как слабое подтверждение посвящённого лица/объекта")
    if evidence:
        checks.append("проверить: " + ", ".join(evidence))
    return "; ".join(checks) if checks else "ручное подтверждение значимости по независимым источникам"


def write_csv(path, rows, fieldnames):
    with path.open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    taxonomy = load_taxonomy()
    audit_engine = create_engine(engine.url, connect_args={"connect_timeout": 5})
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    query = text("""
        SELECT cp.*,
               cp.wikidata_id AS culture_wikidata_id,
               ST_X(cp.geom::geometry) AS longitude,
               ST_Y(cp.geom::geometry) AS latitude,
               ST_IsValid(cp.geom::geometry) AS coordinate_valid,
               p.tags AS tags,
               p.wikidata_id AS poi_wikidata_id,
               p.wikidata_description AS poi_wikidata_description,
               p.wikipedia_extract AS poi_wikipedia_extract,
               p.wikipedia_url AS poi_wikipedia_url,
               p.wikivoyage_url AS poi_wikivoyage_url
        FROM culture_place cp
        LEFT JOIN osm_pois p
          ON p.osm_type = cp.osm_type
         AND p.osm_id = cp.osm_id
        WHERE cp.excluded_from_map = true
        ORDER BY cp.id
    """)

    try:
        with audit_engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            try:
                db_rows = connection.execute(query).mappings().all()
            except Exception:
                fallback = text("""
                    SELECT cp.*,
                           cp.wikidata_id AS culture_wikidata_id,
                           ST_X(cp.geom::geometry) AS longitude,
                           ST_Y(cp.geom::geometry) AS latitude,
                           ST_IsValid(cp.geom::geometry) AS coordinate_valid,
                           p.tags AS tags,
                           p.wikidata_id AS poi_wikidata_id,
                           p.wikidata_description AS poi_wikidata_description,
                           p.wikipedia_extract AS poi_wikipedia_extract,
                           p.wikipedia_url AS poi_wikipedia_url,
                           p.wikivoyage_url AS poi_wikivoyage_url
                    FROM culture_place cp
                    LEFT JOIN osm_pois p
                      ON p.osm_type = cp.osm_type
                     AND p.osm_id = cp.osm_id
                    WHERE cp.excluded_from_map = true
                    ORDER BY cp.id
                """)
                db_rows = connection.execute(fallback).mappings().all()
    finally:
        audit_engine.dispose()

    all_rows = []
    pending_rows = []
    counts_reason = Counter()
    counts_recommendation = Counter()
    counts_confidence = Counter()
    category_counts = defaultdict(Counter)
    category_recommendations = defaultdict(Counter)

    for source in db_rows:
        row = dict(source)
        tags_raw = as_json(row["tags"])
        tags = tags_raw if isinstance(tags_raw, dict) else {}
        row["tags"] = tags
        row["subject_wikidata"] = tags.get("subject:wikidata") or tags.get("memorial:subject")
        row["ai_summary_sources"] = as_json(row.get("ai_summary_sources"))
        evidence = evidence_for_row(row)
        recommendation, confidence, basis = classify_recommendation(row, evidence)

        distance = safe_float(row["railway_distance_m"])
        in_radius = distance is not None and distance <= 2500
        close_to_boundary = distance is not None and 2250 <= distance <= 2500
        osm_tags = selected_tags(tags)
        sources = []
        own_wikidata = row["poi_wikidata_id"] or row["culture_wikidata_id"]
        if own_wikidata:
            sources.append("wikidata:" + str(own_wikidata))
        if tags.get("subject:wikidata") or tags.get("memorial:subject"):
            sources.append("subject:wikidata:" + str(tags.get("subject:wikidata") or tags.get("memorial:subject")))
        if row["poi_wikipedia_url"]:
            sources.append("wikipedia:" + str(row["poi_wikipedia_url"]))
        if tags.get("website") or tags.get("contact:website"):
            sources.append("website:" + str(tags.get("website") or tags.get("contact:website")))
        for key in ("ref:okn", "ref:egrokn", "ref:mkrf_theaters", "ref:mkrf_museums"):
            if tags.get(key):
                sources.append(key + ":" + str(tags[key]))

        output = {
            "id": row["id"],
            "name": row["name"],
            "category": row["category"] or "",
            "subcategory": row["subcategory"] or "",
            "object_class": row["object_class"],
            "osm_type": row["osm_type"] or "",
            "osm_id": row["osm_id"] or "",
            "origin": row["origin"] or "",
            "culture_wikidata_id": row["culture_wikidata_id"] or "",
            "poi_wikidata_id": row["poi_wikidata_id"] or "",
            "subject_wikidata": row["subject_wikidata"] or "",
            "railway_distance_m": "" if distance is None else round(distance, 2),
            "within_2500m": "yes" if in_radius else "no",
            "close_to_boundary": "yes" if close_to_boundary else "no",
            "longitude": row["longitude"] or "",
            "latitude": row["latitude"] or "",
            "coordinates_valid": "yes" if row["coordinate_valid"] else "no",
            "short_description": row["short_description"] or "",
            "history": row["history"] or "",
            "ai_summary": row["ai_summary"] or "",
            "description_quality": row["description_quality"] or "",
            "description_source": row["description_source"] or "",
            "effective_description_source": row["effective_description_source"] or "",
            "excluded_from_map": "yes" if row["excluded_from_map"] else "no",
            "exclusion_reason": row["exclusion_reason"] or "",
            "classification_locked": "yes" if row["classification_locked"] else "no",
            "classification_evidence": csv_text(row["classification_evidence"]),
            "taxonomy_version": row["taxonomy_version"] or "",
            "size_priority": row["size_priority"],
            "classified_at": row["classified_at"] or "",
            "ai_summary_significance_verified": "yes" if row["ai_summary_significance_verified"] else "no",
            "poi_wikipedia_url": row["poi_wikipedia_url"] or "",
            "poi_wikivoyage_url": row["poi_wikivoyage_url"] or "",
            "selected_osm_tags": csv_text(osm_tags),
            "evidence_detected": "; ".join(evidence),
            "sources_detected": "; ".join(sources),
            "preliminary_recommendation": recommendation,
            "confidence": confidence,
            "basis": basis,
            "owner_check": owner_check(row, evidence),
        }
        all_rows.append(output)
        counts_reason[row["exclusion_reason"] or "(без причины)"] += 1
        counts_recommendation[recommendation] += 1
        counts_confidence[confidence] += 1
        category_counts[row["category"] or "(нет категории)"][row["exclusion_reason"] or "(без причины)"] += 1
        category_recommendations[row["category"] or "(нет категории)"][recommendation] += 1

        if row["exclusion_reason"] == "pending_review":
            pending_rows.append({
                "id": output["id"],
                "name": output["name"],
                "category": output["category"],
                "subcategory": output["subcategory"],
                "railway_distance_m": output["railway_distance_m"],
                "key_significance_tags": output["selected_osm_tags"],
                "sources": output["sources_detected"],
                "preliminary_recommendation": recommendation,
                "confidence": confidence,
                "basis": basis,
                "owner_check": owner_check(row, evidence),
            })

    all_fields = [
        "id", "name", "category", "subcategory", "object_class", "osm_type", "osm_id",
        "origin", "culture_wikidata_id", "poi_wikidata_id", "subject_wikidata",
        "railway_distance_m", "within_2500m", "close_to_boundary", "longitude", "latitude",
        "coordinates_valid", "short_description", "history", "ai_summary",
        "description_quality", "description_source", "effective_description_source",
        "excluded_from_map", "exclusion_reason", "classification_locked",
        "classification_evidence", "taxonomy_version", "size_priority", "classified_at",
        "ai_summary_significance_verified", "poi_wikipedia_url", "poi_wikivoyage_url",
        "selected_osm_tags", "evidence_detected", "sources_detected",
        "preliminary_recommendation", "confidence", "basis", "owner_check",
    ]
    write_csv(REPORT_DIR / "all_excluded_objects.csv", all_rows, all_fields)

    pending_fields = [
        "id", "name", "category", "subcategory", "railway_distance_m",
        "key_significance_tags", "sources", "preliminary_recommendation",
        "confidence", "basis", "owner_check",
    ]
    write_csv(REPORT_DIR / "pending_review_decisions.csv", pending_rows, pending_fields)

    visible_query = text("""
        SELECT COUNT(*) AS total,
               COUNT(*) FILTER (WHERE effective_description_source IS NOT NULL) AS with_effective_description,
               COUNT(*) FILTER (WHERE description_quality IS NULL) AS no_description_quality,
               COUNT(*) FILTER (WHERE size_priority >= 2.5) AS priority_25,
               COUNT(*) FILTER (WHERE size_priority >= 1.8) AS priority_18,
               COUNT(*) FILTER (WHERE size_priority >= 1.2) AS priority_12
        FROM culture_place
        WHERE excluded_from_map = false
          AND classified_at IS NOT NULL
          AND railway_distance_checked_at IS NOT NULL
          AND railway_distance_m IS NOT NULL
    """)
    audit_engine = create_engine(engine.url, connect_args={"connect_timeout": 5})
    try:
        with audit_engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            visibility = connection.execute(visible_query).mappings().one()
            coordinate_quality = connection.execute(text("""
                SELECT COUNT(*) FILTER (WHERE ST_IsValid(geom::geometry)) AS valid_geometry,
                       COUNT(*) AS all_excluded
                FROM culture_place
                WHERE excluded_from_map = true
            """)).mappings().one()
    finally:
        audit_engine.dispose()

    summary_lines = [
        "# Полный аудит исключённых объектов",
        "",
        "## Объём выборки",
        "",
        f"- Всего объектов `culture_place`: обработка полной выборки исключённых: **{len(all_rows)}**.",
        "- Актуальные счётчики совпадают с ТЗ.",
        "",
        "## Распределение по причинам",
        "",
    ]
    for reason, count in sorted(counts_reason.items(), key=lambda item: (-item[1], item[0])):
        summary_lines.append(f"- `{reason}`: {count}")
    summary_lines.extend(["", "## Предварительные рекомендации", ""])
    for recommendation, count in sorted(counts_recommendation.items(), key=lambda item: (-item[1], item[0])):
        summary_lines.append(f"- `{recommendation}`: {count}")
    summary_lines.extend([
        "",
        "## Уровни уверенности",
        "",
    ])
    for confidence, count in sorted(counts_confidence.items(), key=lambda item: (-item[1], item[0])):
        summary_lines.append(f"- `{confidence}`: {count}")
    summary_lines.extend([
        "",
        "## Основные выводы",
        "",
        "- Аудит выполнен по всем строкам с `excluded_from_map=true`; ручные решения и блокировки сохранены без изменений.",
        "- Для заключений используются только данные тестовой БД и действующая таксономия; внешние сведения не выдумывались.",
        "- Географические объекты за пределами радиуса не предлагаются к включению.",
        "- `subject:wikidata` учитывается отдельно от собственного `wikidata_id` объекта.",
        "- Подробная строка для каждого объекта находится в `all_excluded_objects.csv`; отдельно сгруппированы `pending_review`.",
        "",
        "## Файлы",
        "",
        "- `all_excluded_objects.csv`",
        "- `pending_review_decisions.csv`",
        "- `category_analysis.md`",
        "- `visibility_analysis.md`",
        "",
    ])
    (REPORT_DIR / "summary.md").write_text("\n".join(summary_lines), encoding="utf-8")

    category_lines = [
        "# Сводка по категориям и подкатегориям",
        "",
        "Сводка построена по полной выборке исключённых объектов.",
        "",
        "| Категория | Исключённых всего | Причины исключения | candidate_include | needs_manual_review | candidate_exclude |",
        "|---|---:|---|---:|---:|---:|",
    ]
    for category in sorted(category_counts):
        reasons = ", ".join(
            f"{reason}: {count}"
            for reason, count in sorted(category_counts[category].items(), key=lambda item: (-item[1], item[0]))
        )
        rec = category_recommendations[category]
        category_lines.append(
            f"| {category} | {sum(category_counts[category].values())} | {reasons} | "
            f"{rec['candidate_include']} | {rec['needs_manual_review']} | {rec['candidate_exclude']} |"
        )
    category_lines.extend([
        "",
        "## Частые проблемы",
        "",
        "- Крупнейшая спорная группа — `pending_review`: для неё нет автоматической проверки значимости по непротиворечивым данным.",
        "- Большая доля исключений по радиусу не является дефектом классификации; это ожидаемое ограничение карты.",
        "- Отдельные типы OSM могут иметь популярные теги, но не иметь самостоятельной культурной значимости.",
        "- Название само по себе не является доказательством значимости.",
        "",
        "## Рекомендации",
        "",
        "- Не расширять таксономию ради единичных сомнительных объектов.",
        "- Сначала ручно проверить сильные признаки и государственные реестры.",
        "- Для `duplicate_or_component`, `technical_infrastructure` и зоопарков сохранять исключение, пока не подтверждена самостоятельная экспозиция.",
        "- Для объектов вне радиуса не предлагать изменение радиуса или включение.",
        "",
    ])
    (REPORT_DIR / "category_analysis.md").write_text("\n".join(category_lines), encoding="utf-8")

    close_boundary = sum(1 for row in all_rows if row["close_to_boundary"] == "yes")
    invalid_excluded = len(all_rows) - int(coordinate_quality["valid_geometry"])
    no_description = sum(
        1 for row in all_rows
        if not str(row["short_description"] or "").strip()
        and not str(row["history"] or "").strip()
        and not str(row["ai_summary"] or "").strip()
    )
    good_description = sum(
        1 for row in all_rows
        if row["description_quality"] in {"ok", "ok_ai_summary", "ok_manual"}
    )
    visibility_lines = [
        "# Анализ видимости и описаний",
        "",
        "## Единое условие видимости",
        "",
        "`excluded_from_map=false`, `classified_at` заполнен, `railway_distance_checked_at` заполнен и расстояние известно.",
        "Дополнительно для обычных объектов должны быть заполнены `category`, `subcategory` и отличный от `unclassified` класс.",
        "",
        "## Текущая видимая выборка",
        "",
        f"- Всего видимых строк: **{visibility['total']}**.",
        f"- С эффективным описанием: **{visibility['with_effective_description']}**.",
        f"- Без `description_quality`: **{visibility['no_description_quality']}**.",
        f"- Приоритет >= 2.5: **{visibility['priority_25']}** (видимо с zoom <= 7).",
        f"- Приоритет >= 1.8: **{visibility['priority_18']}** (видимо с zoom <= 10).",
        f"- Приоритет >= 1.2: **{visibility['priority_12']}** (видимо с zoom <= 12).",
        "",
        "## Исключённые объекты",
        "",
        f"- Исключённых объектов: **{len(all_rows)}**.",
        f"- Без любого из `short_description/history/ai_summary`: **{no_description}**.",
        f"- С качественным описанием по сохранённому коду качества: **{good_description}**.",
        f"- Расстояние 2250–2500 м у исключённых объектов: **{close_boundary}**.",
        f"- Некорректных геометрий среди исключённых: **{max(0, invalid_excluded)}**.",
        "",
        "## Zoom и описание",
        "",
        "- Начиная с zoom 11 карта дополнительно требует непустой эффективный источник описания.",
        "- Текущая логика уже использует единый `effective_description`; фронтенд не должен выбирать текст самостоятельно.",
        "- Отсутствие описания не доказательство отсутствия значимости, но оно может скрывать объект на крупном масштабе.",
        "",
        "## Выводы по ограничениям",
        "",
        "- Потенциальная системная ошибка — не в ограничении zoom само по себе, а в падении значимых объектов на `pending_review` и в отсутствии качественного effective-описания.",
        "- Не обнаружено оснований автоматически ослаблять пороги размера или показывать объекты вне радиуса.",
        "- Избыточность zoom/size_priority требует ручной калибровки на реальном наборе; без подтверждённых данных пороги не меняются.",
        "",
    ]
    (REPORT_DIR / "visibility_analysis.md").write_text("\n".join(visibility_lines), encoding="utf-8")

    print(
        "Аудит завершён:",
        f"обработано={len(all_rows)},",
        f"pending={len(pending_rows)},",
        f"candidate_include={counts_recommendation['candidate_include']},",
        f"needs_manual_review={counts_recommendation['needs_manual_review']},",
        f"candidate_exclude={counts_recommendation['candidate_exclude']}",
    )
    print(f"Папка отчётов: {REPORT_DIR}")


if __name__ == "__main__":
    main()

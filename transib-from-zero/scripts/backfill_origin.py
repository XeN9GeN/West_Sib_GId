"""Отдельное безопасное заполнение origin без запуска классификации."""

import argparse
from dataclasses import dataclass

from sqlalchemy import select, text, update
from sqlalchemy.engine import Connection

from app import models
from app.database import engine


EXPECTED_OSM_COUNT = 2434
EXPECTED_DEMO_COUNT = 40


@dataclass(frozen=True)
class OriginBackfillPlan:
    osm_ids: tuple[int, ...]
    demo_ids: tuple[int, ...]
    unidentified_count: int

    @property
    def counts(self) -> dict[str, int]:
        return {
            "osm": len(self.osm_ids),
            "demo": len(self.demo_ids),
            "unidentified": self.unidentified_count,
        }


def _load_demo_places():
    from scripts.init_data import PLACES

    return [
        {"name": place[0], "lat": float(place[3]), "lon": float(place[4])}
        for place in PLACES
    ]


def build_backfill_plan(
    connection: Connection,
    demo_places: list[dict[str, object]] | None = None,
) -> OriginBackfillPlan:
    if demo_places is None:
        demo_places = _load_demo_places()

    osm_ids = tuple(connection.execute(
        select(models.CulturePlace.id).where(
            models.CulturePlace.origin.is_(None),
            models.CulturePlace.osm_id.is_not(None),
        ).order_by(models.CulturePlace.id)
    ).scalars())
    unidentified_ids = set(connection.execute(
        select(models.CulturePlace.id).where(
            models.CulturePlace.origin.is_(None),
            models.CulturePlace.osm_id.is_(None),
        )
    ).scalars())

    demo_ids = set()
    for demo in demo_places:
        matched = connection.execute(
            text("""
                SELECT id
                FROM culture_place
                WHERE origin IS NULL
                  AND osm_id IS NULL
                  AND name = :name
                  AND ST_DWithin(
                      geom,
                      ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                      1
                  )
            """),
            demo,
        ).scalars()
        demo_ids.update(matched)

    unidentified_ids.difference_update(demo_ids)
    return OriginBackfillPlan(
        osm_ids=osm_ids,
        demo_ids=tuple(sorted(demo_ids)),
        unidentified_count=len(unidentified_ids),
    )


def validate_backfill_plan(plan: OriginBackfillPlan) -> None:
    counts = plan.counts
    if (
        counts["osm"] != EXPECTED_OSM_COUNT
        or counts["demo"] != EXPECTED_DEMO_COUNT
        or counts["unidentified"] != 0
    ):
        raise ValueError(
            "Количество строк не совпало с ожидаемым; запись отменена. "
            f"OSM: {counts['osm']}/{EXPECTED_OSM_COUNT}, "
            f"demo: {counts['demo']}/{EXPECTED_DEMO_COUNT}, "
            f"неопознанных: {counts['unidentified']}/0."
        )


def apply_backfill_plan(connection: Connection, plan: OriginBackfillPlan) -> dict[str, int]:
    validate_backfill_plan(plan)
    osm_result = connection.execute(
        update(models.CulturePlace)
        .where(
            models.CulturePlace.origin.is_(None),
            models.CulturePlace.osm_id.is_not(None),
        )
        .values(origin="osm")
    )
    demo_result = connection.execute(
        update(models.CulturePlace)
        .where(
            models.CulturePlace.id.in_(plan.demo_ids),
            models.CulturePlace.origin.is_(None),
            models.CulturePlace.osm_id.is_(None),
        )
        .values(origin="demo")
    )
    applied = {
        "osm": max(0, osm_result.rowcount or 0),
        "demo": max(0, demo_result.rowcount or 0),
    }
    if applied != {"osm": EXPECTED_OSM_COUNT, "demo": EXPECTED_DEMO_COUNT}:
        raise RuntimeError(
            "Число обновлённых строк изменилось внутри транзакции; "
            f"операция должна быть отменена: {applied}."
        )
    return applied


def _print_summary(plan: OriginBackfillPlan, *, dry_run: bool) -> None:
    counts = plan.counts
    print(f"{'Сухой прогон' if dry_run else 'План записи'} backfill origin:")
    print(f"  OSM: {counts['osm']} (ожидается {EXPECTED_OSM_COUNT})")
    print(f"  demo: {counts['demo']} (ожидается {EXPECTED_DEMO_COUNT})")
    print(f"  не опознано: {counts['unidentified']} (ожидается 0)")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="Отдельный backfill origin; классификация и обогащение не запускаются."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Только показать план (режим по умолчанию).")
    mode.add_argument("--apply", action="store_true", help="Записать origin после проверки количества.")
    args = parser.parse_args(argv)
    dry_run = not args.apply

    with engine.begin() as connection:
        if dry_run:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        plan = build_backfill_plan(connection)
        _print_summary(plan, dry_run=dry_run)
        validate_backfill_plan(plan)
        if not dry_run:
            applied = apply_backfill_plan(connection, plan)
            print(f"В транзакции обновлён только origin: {applied}.")
        else:
            print("Запись не выполнялась.")


if __name__ == "__main__":
    main()

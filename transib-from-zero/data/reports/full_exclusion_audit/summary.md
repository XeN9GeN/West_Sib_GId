# Полный аудит исключённых объектов

## Объём выборки

- Всего объектов `culture_place`: обработка полной выборки исключённых: **2473**.
- Актуальные счётчики совпадают с ТЗ.

## Распределение по причинам

- `pending_review`: 1289
- `outside_railway_radius`: 741
- `insufficient_cultural_significance`: 169
- `insufficient_tourism_value`: 119
- `unsupported_object_type`: 89
- `individual_zoo_animal_or_enclosure`: 60
- `duplicate_or_component`: 4
- `technical_infrastructure`: 2

## Предварительные рекомендации

- `needs_manual_review`: 1429
- `candidate_exclude`: 1042
- `candidate_include`: 2

## Уровни уверенности

- `low`: 1069
- `high`: 1042
- `medium`: 362

## Основные выводы

- Аудит выполнен по всем строкам с `excluded_from_map=true`; ручные решения и блокировки сохранены без изменений.
- Для заключений используются только данные тестовой БД и действующая таксономия; внешние сведения не выдумывались.
- Географические объекты за пределами радиуса не предлагаются к включению.
- `subject:wikidata` учитывается отдельно от собственного `wikidata_id` объекта.
- Подробная строка для каждого объекта находится в `all_excluded_objects.csv`; отдельно сгруппированы `pending_review`.

## Файлы

- `all_excluded_objects.csv`
- `pending_review_decisions.csv`
- `category_analysis.md`
- `visibility_analysis.md`

# Полный аудит исключённых объектов

## Подключение

- БД из конфигурации до подключения: `transsib_test`.
- Фактическая БД: `transsib_test`.
- Транзакция: `READ ONLY`.
- Подключение к другой БД запрещено проверкой `current_database()`.
- Внешние источники не запрашивались; наличие ссылок не интерпретировалось как проверка содержимого.

## Объём выборки

- Всего объектов `culture_place`: обработка полной выборки исключённых: **2473**.
- SQL-счётчик исключённых: **2473**.
- SQL-счётчик `pending_review`: **1289**.
- Строк в общем CSV: **2473**.
- Строк в pending CSV: **1289**.
- Связанных записей OSM: **2456**.
- Исключённых без связанной записи OSM: **17**.
- С собственным Wikidata: **146**.
- Только с `subject:wikidata`: **122**.

## Проверки полноты

- Все проверки полноты пройдены: ID уникальны, нет пропусков и дубликатов, распределение по причинам совпадает с SQL.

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

- `needs_manual_review`: 2405
- `candidate_exclude`: 66
- `candidate_include`: 2

## Уровни уверенности

- `low`: 2394
- `high`: 66
- `medium`: 13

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

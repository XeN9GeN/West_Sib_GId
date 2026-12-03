# Сводка по категориям и подкатегориям

Сводка построена по полной выборке исключённых объектов.

| Категория | Исключённых всего | Причины исключения | candidate_include | needs_manual_review | candidate_exclude |
|---|---:|---|---:|---:|---:|
| (нет категории) | 896 | outside_railway_radius: 741, unsupported_object_type: 89, individual_zoo_animal_or_enclosure: 60, duplicate_or_component: 4, technical_infrastructure: 2 | 0 | 15 | 881 |
| cultural_institutions | 155 | pending_review: 155 | 2 | 153 | 0 |
| heritage | 946 | pending_review: 843, insufficient_cultural_significance: 103 | 0 | 909 | 37 |
| natural_heritage | 13 | insufficient_cultural_significance: 12, insufficient_tourism_value: 1 | 0 | 3 | 10 |
| railway_heritage | 87 | insufficient_cultural_significance: 54, pending_review: 33 | 0 | 70 | 17 |
| religious_heritage | 248 | pending_review: 248 | 0 | 248 | 0 |
| tourism_recreation | 128 | insufficient_tourism_value: 118, pending_review: 10 | 0 | 31 | 97 |

## Частые проблемы

- Крупнейшая спорная группа — `pending_review`: для неё нет автоматической проверки значимости по непротиворечивым данным.
- Большая доля исключений по радиусу не является дефектом классификации; это ожидаемое ограничение карты.
- Отдельные типы OSM могут иметь популярные теги, но не иметь самостоятельной культурной значимости.
- Название само по себе не является доказательством значимости.

## Рекомендации

- Не расширять таксономию ради единичных сомнительных объектов.
- Сначала ручно проверить сильные признаки и государственные реестры.
- Для `duplicate_or_component`, `technical_infrastructure` и зоопарков сохранять исключение, пока не подтверждена самостоятельная экспозиция.
- Для объектов вне радиуса не предлагать изменение радиуса или включение.

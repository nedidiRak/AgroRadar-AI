# AgroRadar AI 5.0 · Схема хранения

## Участки, сезоны и сотрудники

Рабочая база — `monitoring.sqlite3`. В диаграммах показаны ключи и основные связи. Сплошная линия обозначает связь с внешним ключом на новой установке. Пунктиром обозначена логическая связь по сохранённому идентификатору, в том числе с историческими таблицами версии 4.

```mermaid
erDiagram
    fields ||--o| field_geometries : "сохранённый контур"
    fields ||--o{ field_seasons : "история культур"
    fields ||--o{ field_observations : "наблюдения"
    fields ||--o{ agricultural_operations : "работы"
    field_seasons o|--o{ field_observations : "сезон известен"
    field_seasons o|--o{ agricultural_operations : "сезон известен"
    fields {
        integer id PK
        text name
        text name_key
        real area_ha
        real lat
        real lon
        text crop
        text crop_id
        text crop_stage_code
        text registered_at
        integer archived
    }
    field_geometries {
        integer field_id PK,FK
        text coordinates
    }
    field_seasons {
        integer id PK
        integer field_id FK
        integer year
        text crop
        text status
        text responsible
        real planned_yield
        real actual_yield
    }
    field_observations {
        integer field_id PK,FK
        text id PK
        integer season_id FK
        text observed_on
        text author
        text text
    }
    agricultural_operations {
        integer id PK
        integer field_id FK
        integer season_id FK
        text kind
        text worked_on
        text responsible
        real area_ha
    }
```

В `field_schema` хранятся версия структуры реестра, следующий идентификатор поля и флаг совместимой выгрузки. Уникальные частичные индексы исключают повтор названия действующего поля и два активных сезона на одном участке. Значения урожайности в т/га и площади в га неотрицательны. Неизвестный показатель отличается от нуля. Координаты в сохранённом кольце GeoJSON записаны в порядке «долгота, широта». Демонстрационный контур без пользовательской геометрии вычисляется при показе.

## Задания, обследования и фотографии

```mermaid
erDiagram
    fields ||--o{ field_tasks : "участок задания"
    field_seasons o|--o{ field_tasks : "сезон"
    alerts o|--o{ field_tasks : "повод"
    field_tasks ||--o{ task_history : "события"
    fields ||--o{ field_inspections : "участок осмотра"
    field_seasons o|--o{ field_inspections : "сезон"
    field_tasks o|--o{ field_inspections : "выполнение"
    alerts o|--o{ field_inspections : "проверка"
    field_inspections ||--o{ inspection_photos : "снимки"
    field_tasks {
        integer id PK
        integer field_id FK
        integer season_id FK
        integer alert_id FK
        text assigned_to
        text assignee_id
        text status
        text due_date
    }
    task_history {
        integer id PK
        integer task_id FK
        text actor_id
        text event
        text created_at
    }
    field_inspections {
        integer id PK
        integer field_id FK
        integer season_id FK
        integer alert_id FK
        integer task_id FK
        text client_id
        text author_id
        text status
        integer version
    }
    inspection_photos {
        integer id PK
        integer inspection_id FK
        integer field_id FK
        text client_id
        text filename UK
    }
```

В существующей таблице заданий версии 4 сохраняются исходные строки. Новые столбцы добавляются без принудительного восстановления внешних ключей для старых ссылок на удалённые поля и предупреждения. Сервер сверяет принадлежность связанных записей полю при записи. Уникальные сочетания автора и клиентского номера осмотра, а для фото ещё и номера осмотра, предотвращают дубли. Версия черновика защищает правки от молчаливой перезаписи. Двоичные файлы находятся в `photos/`.

## Прогнозы и история

```mermaid
erDiagram
    fields ||--o{ weather_snapshots : "все получения"
    fields ||--o| weather_failures : "ошибка"
    fields ||..o{ forecast_archives : "архив по дням"
    fields ||..o{ snapshots : "оценки риска"
    fields ||..o{ alerts : "сигналы по факторам"
    fields o|..o{ activity : "действия"
    weather_snapshots {
        integer id PK
        integer field_id FK
        text received_at
        text period_from
        text period_to
        text rules_version
        text weather_json
        text forecast_json
        text risk_json
    }
    alerts {
        integer id PK
        integer field_id
        text factor
        text status
        text first_seen
        text last_seen
    }
```

Один сигнал на пару «поле, фактор» хранит последнее состояние. Его идентификатор может использоваться при повторном появлении риска. Отдельная история неизменяемых снимков `weather_snapshots` доступна до удаления по сроку хранения. В `weather_requests` сохраняется время попыток для общего бюджета. Дневной архив интерфейса и журнал изменения уровней риска сохранены отдельно. Каталог культур и научных записей загружается из `backend/app/agrorisk_research.json`.

## Данные вне основной базы

| Хранилище | Назначение |
|---|---|
| `ui_layouts.sqlite3` | `workspaces` хранит персональные виджеты и ревизии. `onboarding` хранит прогресс по ключу из аккаунта, роли и версии маршрута. |
| `viewer_accounts.json` | Идентификаторы сотрудников, роли и хеши паролей. Старые записи без роли читаются как наблюдатели. Идентификатор сохраняет связь с заданием при восстановлении. |
| `admin_access.txt` либо переменная окружения | Пароль встроенного администратора. |
| IndexedDB | Локальные черновики осмотров и прикреплённые файлы в профиле браузера. До отправки на сервер в его резервную копию не входят. |

Обычный ZIP сохраняет рабочую базу, серверные фотографии и персональные макеты при их наличии. Секреты и аккаунты восстанавливаются отдельно по [инструкции](FIELD_STORAGE.md).

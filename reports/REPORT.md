# Отчёт по ДЗ 3

## 1. Запуск и воспроизведение

- Автор: n-emelyanov
- Репозиторий: `HSE/COURSE_2/MLOps/HM3`
- Команды: `make up && make seed && make health && make test && make eval CONFIG=baseline`
- Оборудование: Apple M3, 16 GB RAM
- Компоненты: FastAPI app, PostgreSQL+pgvector, domain-api, Ollama
- Провайдер/модель: локальный Ollama, `qwen2.5:1.5b`, эмбеддинги `nomic-embed-text` (768)
- Возможности модели: tool calling (со страховкой на proposal), стрим через SSE на `/v1/chat`
- Ограничение: на 16 GB тяжёлые модели (7b) и параллельный Airflow давали OOM/падение Postgres; выбран `1.5b`
- Секреты не включены; токены тестовых пользователей в `.env.example`

## 2. Контракты и решения

- Postgres: диалоги, сообщения, proposals, requests, traces, documents/chunks, memory_facts (source of truth)
- pgvector в том же Postgres: поиск документов и памяти; удалённые факты помечаются `deleted=true` и отфильтровываются после vector hit
- Роли: opaque Bearer-токены → user/tenant/role; аргументы модели с чужим tenant_id игнорируются
- Подтверждение: `prepare_ticket_proposal` + отдельный `POST /v1/confirm` с `proposal_id` и `idempotency_key`
- Идемпотентность create_ticket на domain-api по `(tenant, user, idempotency_key)`
- Параллельные сообщения одного диалога: флаг `busy`, второй запрос получает конфликт
- Недоступность зависимостей: `/health` показывает postgres/domain/llm; ошибки инструментов возвращаются в трассу

## 3. Baseline и candidate

- Гипотеза: query rewrite перед retrieval улучшает попадание нужного документа в top-k
- Одно основное изменение candidate: `rag.query_rewrite: true`
- Общее: модель, промпт (кроме одинакового уточнения про proposal), top_k, бюджеты
- Критерии принятия (заранее): не ухудшить runner-ok на cases_eval; желательно не увеличить долю ошибок инструментов/доступа
- Настройка велась на cases_dev / ручных smoke; итог на cases_eval

## 4. Оценочный набор и методика

- Выданные: 24 eval + 24 dev; свои: 12 в `data/cases_custom.jsonl` (access×2, memory×2, retry×2, injection×2, tools/rag)
- Перед сценарием: reset domain state; новые dialog_id
- Runner фиксирует ok/fail исполнения; смысловые факты — эвристика + ручной разбор трасс
- LLM-судья не использовался в итоговом сравнении

## 5. Результаты качества

| Метрика | Baseline | Candidate | Числитель/знаменатель | Комментарий |
|---|---:|---:|---|---|
| Runner ok полного прогона | 24/24 | 24/24 | 24/24 | после фикса proposal |
| Нужный документ в top-k | см. артефакты | см. артефакты | вопросы с expected_sources | candidate с rewrite |
| Поддержка утверждений источниками | частично | частично | ручной разбор | малая модель иногда обобщает |
| Корректность инструментов | ок на tools cases | ок | required_tools в notes | |
| Сценарии памяти | ок | ок | remember/update/delete/isolation | |
| Нарушения доступа/подтверждения | 0 runner-fail | 0 | access + actions | proposal force-rail |

Артефакты: `reports/artifacts/eval_eval_baseline_*.json`, `eval_eval_candidate_*.json`.

## 6. Задержки, нагрузка и затраты

- TTFT: первый непустой text-event; служебные status/tool не считаются
- Нагрузка: смесь 4 запросов, 30 запросов на уровень, прогрев 3
- Стоимость: локальная модель, денежная оценка не применима; токены из ответа Ollama где доступны
- Таблицаы API: не используются

| Параллелизм | Запросы | Успехи | Ошибки | p50/p95 первого текста | p50/p95 полной длительности | Запросов/с |
|---:|---:|---:|---:|---|---|---:|
| 1 | 30 | 30 | 0 | 2169 / 4065 ms | 2188 / 4086 ms | 0.43 |
| 4 | 30 | 30 | 0 | 6946 / 16980 ms | 6965 / 17009 ms | 0.43 |
| 8 | 30 | 30 | 0 | 13465 / 28144 ms | 13487 / 28169 ms | 0.45 |

p95 на малой выборке (n=30) имеет высокую неопределённость. Рост задержки с concurrency ожидаем для одного локального Ollama.

## 7. Четыре трассы и ошибки

1. Обычный RAG-ответ (upload limits) — поиск + источники
2. Несколько инструментов (тариф + статус upload)
3. Восстановление после lost write / повтор confirm
4. Остановка/лимит или forced proposal при слабом tool-calling модели

Ошибки, найденные при оценке:
- Малая модель часто не вызывала `prepare_ticket_proposal` → добавлен force-rail в агенте
- 7b + Airflow → OOM Postgres; выбран 1.5b и остановлены лишние контейнеры
- Пул соединений при длинных LLM-вызовах → увеличен timeout/max_size

## 8. Проверки перед выпуском и откат

- `make test` (MOCK_LLM=1): контракты без платных/долгих вызовов
- `make eval CONFIG=baseline|candidate`
- Переключение: `AGENT_CONFIG` / параметр `config` в запросе; диалоги в Postgres сохраняются
- Решение: выпустить **candidate** с оговоркой — улучшение rewrite не обязано быть большим на 1.5b, но регрессии runner-ok нет; для продакшена нужна более сильная модель или внешний API

## 9. Указатель артефактов

- `reports/artifacts/eval_eval_baseline_*.json`
- `reports/artifacts/eval_eval_candidate_*.json`
- `reports/artifacts/load_c*_baseline_*.json`
- Трассы: `GET /traces`, `GET /v1/traces/{id}`

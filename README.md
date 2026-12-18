# ML Ops · ДЗ 3 · NimbusDesk support agent

Условие: [ASSIGNMENT.md](ASSIGNMENT.md). Шаблон отчёта: [reports/REPORT_TEMPLATE.md](reports/REPORT_TEMPLATE.md).

Простой стенд: FastAPI-агент + PostgreSQL/pgvector + отдельный domain HTTP API. Трассы в Postgres и страница `/traces`.

## Быстрый старт (локальная модель через Ollama)

На Apple Silicon / 16 GB по умолчанию `qwen2.5:1.5b` + `nomic-embed-text` (быстрее; 7b рядом с Postgres часто ловит OOM).

```bash
brew install ollama
brew services start ollama
ollama pull qwen2.5:1.5b
ollama pull nomic-embed-text

cp .env.example .env   # уже настроено на host.docker.internal:11434
make up
make seed
make health
make test              # принудительно без LLM (LLM_API_KEY пустой в контейнере)
```

`make health` должен показать `"llm": "configured"`. Без ключа/Ollama работает mock для контрактных тестов; для eval нужна живая модель.

## Команды

| Команда | Смысл |
|---|---|
| `make up` | Собрать и запустить, данные сохранить |
| `make health` | Проверить app/postgres/domain; отдельно статус LLM |
| `make seed` | Загрузить knowledge + сбросить domain state |
| `make test` | Автопроверки без платных вызовов |
| `make eval CONFIG=baseline` | Прогон `cases_eval` |
| `make load CONFIG=baseline CONCURRENCY=4` | Нагрузка |
| `make down` | Остановить, данные сохранить |
| `make clean` | Удалить volume/work только этого проекта |

## Auth

Непрозрачные токены из `.env`:

- `TOKEN_ALICE` / `TOKEN_ANTON` / `TOKEN_OLGA` / `TOKEN_BORIS`

Пример:

```bash
curl -s -X POST http://127.0.0.1:18080/v1/chat/sync \
  -H "Authorization: Bearer token-alice" \
  -H "Content-Type: application/json" \
  -d '{"text":"Какой у моей организации тариф?","dialog_id":"demo-1"}'
```

Создание обращения: сначала сообщение «подготовь обращение…», затем `POST /v1/confirm` с `proposal_id` (не свободное «да»).

## Конфиги

- `configs/baseline.yaml`
- `configs/candidate.yaml` — одно изменение: `rag.query_rewrite: true`

## Структура

```
app/           агент, RAG, память, SSE
domain_api/    тариф/статус/tickets поверх service_state.json
configs/       baseline и candidate
data/          выданные фикстуры
scripts/       eval_runner, load_runner
tests/         офлайн-проверки контрактов
reports/       шаблон отчёта и artifacts/
```

## Сдача

Репозиторий публикуется в аккаунт [n-emelyanov](https://github.com/n-emelyanov?tab=repositories). Секреты в git не класть.

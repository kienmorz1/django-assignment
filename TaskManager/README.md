# Task Manager API

A REST API where you type a task in plain English, such as *"Remind me to pay rent on the 1st of every month"*,
and get a structured task back.

- **Natural-language creation** — `POST /api/tasks/from-text/` turns a sentence into a task (title, due date, recurrence, priority).
- **Subtasks** — one level deep, plus an automatic "break this task down" endpoint.
- **Safe retries** — an optional `Idempotency-Key` header makes `POST` requests repeatable without duplicates.
- **One error shape** — every 4xx/5xx looks the same.
- **Filtering, search, ordering and pagination** on the task list.
- **Docs** — Swagger UI at `/api/docs/` and a hand-written spec in [`openapi.yaml`](openapi.yaml).

The natural-language step sits behind one swappable function (`parse_task_text`), so the current spaCy-based
parser can later be replaced by an LLM without touching the views.

**Stack:** Python 3.13, Django 6, Django REST Framework, django-filter, drf-spectacular, spaCy + dateparser, Postgres (Docker).

---

## Setup

You need Python 3.13 and Docker (with `docker-compose`).

```bash
# 1. virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. dependencies (includes the spaCy English model used by the parser)
pip install -r requirements.txt
# if the model line fails:  python -m spacy download en_core_web_sm

# 3. Postgres in Docker (localhost:5432, user/password/db: postgres)
docker-compose up -d

# 4. create the tables
python manage.py migrate

# 5. run the server  ->  http://localhost:8000
python manage.py runserver

# optional: run the tests (needs the Postgres container running)
python manage.py test
```

Interactive docs: <http://localhost:8000/api/docs/> · generated schema: `/api/schema/`

The connection settings are in `config/settings.py` (`DATABASES`).

## Swapping the parser

The default parser is rule-based (spaCy + dateparser). To swap in a different one, write a function with the signature below and point `TASK_PARSER` in `settings.py` at it:

```python
# tasks/ai.py
def parse_task_text(text: str, today: datetime.date) -> dict:
    """
    Returns {"title": str, "description": str, "due_date": date | None,
             "recurrence": str | None, "priority": "low"|"medium"|"high" (optional)}.
    May raise ParserUnavailableError (-> 503). Any other exception -> 502.
    """
```

The returned dictionary is passed through `TaskSerializer` exactly like user input ("never trust the output"). If it
fails validation the API returns **502** and saves nothing. `break_down_task(task) -> list[dict]`
(`TASK_BREAKDOWN`) is swappable the same way.

---

## The `Task` model

| Field | Type | Rules |
|---|---|---|
| `title` | CharField(200) | required, not empty |
| `description` | TextField | required, not empty |
| `completed` | BooleanField | default `false`; must be a real `true`/`false` |
| `due_date` | DateField | optional (`null`); `YYYY-MM-DD`, must be a real date (`2026-02-30` is rejected) |
| `priority` | CharField | `low` / `medium` / `high`, default `medium` |
| `parent` | FK to self | optional, `on_delete=CASCADE`, `related_name="subtasks"` |
| `created_at`, `updated_at` | DateTimeField | automatic |

A subtask cannot have subtasks (one level only).

---

## Errors

Every error response (400, 404, 405, 422, 502, 503) has exactly this shape. `code` and `message` are always strings:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Validation failed",
    "details": [{ "field": "title", "issue": "must not be empty" }]
  }
}
```

| Status | `code` | When |
|---|---|---|
| 400 | `VALIDATION_ERROR` | invalid input, bad filter value |
| 400 | `INVALID_OPERATION` | subtask of a subtask, breaking down a subtask |
| 400 | `BAD_REQUEST` | malformed JSON |
| 404 | `NOT_FOUND` | no such task, page out of range, unknown URL |
| 405 | `METHOD_NOT_ALLOWED` | e.g. `PUT /api/tasks/` |
| 422 | `IDEMPOTENCY_KEY_REUSED` | same `Idempotency-Key` with a different request |
| 502 | `PARSER_ERROR`, `PARSER_OUTPUT_INVALID`, `BREAKDOWN_ERROR`, `BREAKDOWN_OUTPUT_INVALID` | the parser/breakdown crashed or produced invalid data; nothing was saved |
| 503 | `SERVICE_UNAVAILABLE` | parser unavailable (e.g. the spaCy model is not installed) |

**Example: validation error**

```http
POST /api/tasks/
Content-Type: application/json

{"title": "", "description": "x", "due_date": "2026-02-30", "priority": "urgent", "completed": "yes"}
```

```http
HTTP/1.1 400 Bad Request

{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Validation failed",
    "details": [
      {"field": "title",     "issue": "must not be empty"},
      {"field": "completed", "issue": "must be a boolean (true or false)"},
      {"field": "due_date",  "issue": "must be a valid date in YYYY-MM-DD format"},
      {"field": "priority",  "issue": "must be one of low, medium, high"}
    ]
  }
}
```

**Example: not found**

```http
GET /api/tasks/999/        ->  404

{"error": {"code": "NOT_FOUND", "message": "Task not found", "details": []}}
```

---

## Endpoints

| Method | URL | Purpose |
|---|---|---|
| `POST` | `/api/tasks/` | create a task *(Idempotency-Key)* |
| `GET` | `/api/tasks/` | list tasks: filter, search, order, paginate |
| `GET` | `/api/tasks/{id}/` | get one task |
| `PUT` | `/api/tasks/{id}/` | replace a task |
| `PATCH` | `/api/tasks/{id}/` | update part of a task |
| `DELETE` | `/api/tasks/{id}/` | delete a task and its subtasks |
| `POST` | `/api/tasks/from-text/` | create a task from plain English *(Idempotency-Key)* |
| `GET` / `POST` | `/api/tasks/{id}/subtasks/` | list / create subtasks |
| `POST` | `/api/tasks/{id}/breakdown/` | auto-create subtasks *(Idempotency-Key)* |

Timestamps below are shortened for readability.

### `POST /api/tasks/` — create a task

```http
POST /api/tasks/
{"title": "Write report", "description": "Quarterly numbers", "due_date": "2026-12-05", "priority": "high"}
```
```http
HTTP/1.1 201 Created

{
  "id": 1, "title": "Write report", "description": "Quarterly numbers",
  "completed": false, "due_date": "2026-12-05", "priority": "high",
  "parent": null, "subtasks": [],
  "created_at": "2026-11-27T15:37:41Z", "updated_at": "2026-11-27T15:37:41Z"
}
```

### `GET /api/tasks/` — list, filter, paginate

```http
GET /api/tasks/?priority=high&page_size=5
```
```http
HTTP/1.1 200 OK

{
  "count": 1, "next": null, "previous": null,
  "results": [ { "id": 1, "title": "Write report", "priority": "high", "...": "..." } ]
}
```

| Query param | Meaning |
|---|---|
| `completed` | `true` or `false` |
| `priority` | `low`, `medium` or `high` |
| `due_date`, `due_before`, `due_after` | exact / on-or-before / on-or-after, `YYYY-MM-DD` |
| `parent` | a task id (its subtasks) or `none` (top-level tasks only) |
| `search` | text in title or description |
| `ordering` | `created_at`, `due_date`, `title` or `priority`; prefix `-` to reverse (default: newest first) |
| `page`, `page_size` | page number; size defaults to 10, max 100 |

A bad value (e.g. `?priority=urgent`) returns a 400 in the standard error shape; a page beyond the last returns 404.

### `GET /api/tasks/{id}/` — get one task

```http
GET /api/tasks/1/   ->  200   (same body as the create response)
GET /api/tasks/999/ ->  404   {"error": {"code": "NOT_FOUND", "message": "Task not found", "details": []}}
```

### `PATCH /api/tasks/{id}/` — update part of a task

```http
PATCH /api/tasks/1/
{"completed": true}
```
```http
HTTP/1.1 200 OK

{ "id": 1, "title": "Write report", "completed": true, "...": "..." }
```

### `PUT /api/tasks/{id}/` — replace a task

`title` and `description` are required. `completed` and `priority` go back to their defaults (`false`, `medium`) if
left out; `due_date` and `parent` keep their current value unless you send them (send `null` to clear one).

```http
PUT /api/tasks/1/
{"title": "Write report v2", "description": "Quarterly numbers", "priority": "medium"}
```
```http
HTTP/1.1 200 OK

{ "id": 1, "title": "Write report v2", "completed": false, "priority": "medium", "...": "..." }
```

### `DELETE /api/tasks/{id}/` — delete

```http
DELETE /api/tasks/1/   ->  204 No Content
```
Deleting a task also deletes its subtasks.

### `POST /api/tasks/from-text/` — create a task from plain English (AI endpoint)

```http
POST /api/tasks/from-text/
{"text": "Remind me to pay rent on the 1st of every month"}
```
```http
HTTP/1.1 201 Created

{
  "id": 2,
  "title": "Pay rent",
  "description": "Remind me to pay rent on the 1st of every month",
  "completed": false,
  "due_date": "2026-12-01",
  "priority": "medium",
  "parent": null,
  "subtasks": [],
  "created_at": "2026-11-27T15:37:43Z",
  "updated_at": "2026-11-27T15:37:43Z",
  "recurrence": "monthly"
}
```

- `description` is the original sentence. `recurrence` is returned for information only: the model has no field for it, so it is not stored.
- What the rule-based parser understands: `today`, `tomorrow`, `in 3 days`, `next week`, weekday names (`by friday`), `March 5`, `the 1st` / `on the 30th`, and recurrence such as `every month`, `each week`, `every monday`, `every 2 weeks`, `daily`. `urgent` / `asap` set the priority to `high`. A date it cannot understand is ignored (the task gets no due date).
- Errors: empty or missing `text` -> 400; parser crash or invalid output -> 502 (nothing saved); parser unavailable -> 503.

```http
POST /api/tasks/from-text/
{"text": "   "}
```
```http
HTTP/1.1 400 Bad Request

{"error": {"code": "VALIDATION_ERROR", "message": "Validation failed",
           "details": [{"field": "text", "issue": "must not be empty"}]}}
```

### `POST /api/tasks/{id}/subtasks/` and `GET /api/tasks/{id}/subtasks/`

```http
POST /api/tasks/1/subtasks/
{"title": "Collect data", "description": "From finance"}
```
```http
HTTP/1.1 201 Created

{ "id": 3, "title": "Collect data", "description": "From finance", "completed": false,
  "due_date": null, "priority": "medium", "parent": 1, "subtasks": [], "...": "..." }
```

`parent` always comes from the URL. `GET` returns a plain list of that task's subtasks.
If the task is itself a subtask:

```http
POST /api/tasks/3/subtasks/   ->  400

{"error": {"code": "INVALID_OPERATION", "message": "A subtask cannot have subtasks", "details": []}}
```

### `POST /api/tasks/{id}/breakdown/` — auto-create subtasks (AI endpoint)

Calls `break_down_task(task)`. The rule-based version splits the title on commas / `and` / `then`; a title with a
single part gets a *Plan / Do / Review* template. Every item is validated before anything is saved; if one is invalid,
nothing is saved and the API returns 502. A subtask cannot be broken down (400).

```http
POST /api/tasks/4/breakdown/        # task 4 is "Plan trip, book flights and pack bags"
```
```http
HTTP/1.1 201 Created

[
  {"id": 5, "title": "Plan trip",    "parent": 4, "priority": "medium", "...": "..."},
  {"id": 6, "title": "Book flights", "parent": 4, "priority": "medium", "...": "..."},
  {"id": 7, "title": "Pack bags",    "parent": 4, "priority": "medium", "...": "..."}
]
```

### Idempotent retries — `Idempotency-Key`

Add the optional header to `POST /api/tasks/`, `POST /api/tasks/from-text/` and `POST /api/tasks/{id}/breakdown/`.

```http
POST /api/tasks/
Idempotency-Key: abc-123
{"title": "Pay invoice", "description": "#42"}      ->  201 Created   (task id 8)

POST /api/tasks/                                    # same key, same body: retry
Idempotency-Key: abc-123
{"title": "Pay invoice", "description": "#42"}      ->  201, header "Idempotent-Replayed: true"
                                                        (the same task id 8; nothing new is created)

POST /api/tasks/                                    # same key, different body
Idempotency-Key: abc-123
{"title": "Other", "description": "#43"}            ->  422
```
```json
{"error": {"code": "IDEMPOTENCY_KEY_REUSED",
           "message": "Idempotency-Key was already used with a different request",
           "details": [{"field": "Idempotency-Key", "issue": "reused with a different body or endpoint"}]}}
```

- A replay returns the stored response and does **not** call the parser again.
- Only successful (2xx) responses are stored, so after a 400 the client can fix the input and retry with the same key.
- The store is an in-memory dict (`tasks/idempotency.py`): it works for one server process and is cleared on restart.

---

## What the AI-generated checklist missed, and what I changed

The checklist covered the headline rules (validation, the error shape, the endpoints, idempotency). These are the
gaps found while building and testing, and the fixes:

- **DRF silently converts types.** `completed: "yes"` counted as `true`, and `title: 123` or `text: 5.5` became strings.
  A test caught `text: 5.5` returning 201. I added `StrictBooleanField` and `StrictCharField`, which accept only real
  booleans and strings.
- **Errors raised by DRF itself ignored the shape.** Bad filter values, a page out of range, malformed JSON, a wrong
  method and `/api/tasks/abc/` all answered `{"detail": ...}` or an HTML page. I added a global exception handler and a
  JSON `handler404`, and made the lookup treat non-numeric ids as "not found".
- **Idempotency was under-specified.** The same key on a different endpoint, or two parallel requests with the same key,
  could slip through. The store now remembers the path and body, returns 422 on any mismatch, stores only 2xx
  responses, and checks-then-creates under a lock.
- **"Subtasks can't have subtasks" had more than one way in.** Besides the subtask and breakdown endpoints, a task could
  become a subtask via `POST /api/tasks/` with a `parent`, or via `PATCH`. The serializer now also rejects a subtask as
  parent, a task as its own parent, and a task that already has subtasks becoming one.
- **`description` is required, but a sentence has no separate description.** The parser uses the original text.
  Recurrence has no model field (the model is fixed by the assignment), so it is returned in the response but not stored.
- **Breakdown must be all-or-nothing.** Every item is validated first, and the saves run in one transaction.
- **The first parser was a pile of regular expressions.** I replaced it with spaCy (finds the date phrase and the grammar)
  and dateparser (turns phrases into dates). Neither library handles everything: spaCy misses `every monday`, and
  dateparser turns `the 1st` into a wrong date, so day-of-month and recurrence use a few plain `datetime` lines.
- **The project scaffold did not match the spec.** The existing stub model used different priority codes and had no
  `parent`, and `config/urls.py` included the wrong module. I replaced the model with the assignment's and fixed the include.

---

## Project layout

```
config/               settings, root urls
tasks/models.py       Task
tasks/serializers.py  validation (strict fields, subtask rules)
tasks/filters.py      list filters, search, ordering
tasks/views.py        TaskViewSet: CRUD + from-text, subtasks, breakdown
tasks/errors.py       the one error shape + exception handler
tasks/idempotency.py  Idempotency-Key store
tasks/ai.py           parse_task_text, break_down_task (swappable)
tasks/tests.py        46 tests
openapi.yaml          hand-written API description
docker-compose.yml    Postgres
```

from datetime import date

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from . import idempotency
from .ai import break_down_task, parse_task_text
from .models import Task


# Fake parsers/breakdowns used with override_settings
def bad_parser(text, today):
    return {"title": "", "description": text, "due_date": "2026-02-30"}


def crashing_parser(text, today):
    raise RuntimeError("boom")


def unavailable_parser(text, today):
    from .ai import ParserUnavailableError
    raise ParserUnavailableError("parser is not available")


def counting_parser(text, today):
    counting_parser.calls += 1
    return {"title": "Counted", "description": text, "due_date": None}


counting_parser.calls = 0


def invalid_breakdown(task):
    return [{"title": "ok", "description": "d"}, {"title": "", "description": "d"}]


ERROR_KEYS = {"code", "message", "details"}


def assert_error_shape(testcase, response, status, code=None):
    testcase.assertEqual(response.status_code, status)
    body = response.json()
    testcase.assertEqual(set(body), {"error"})
    testcase.assertEqual(set(body["error"]), ERROR_KEYS)
    testcase.assertIsInstance(body["error"]["code"], str)
    testcase.assertIsInstance(body["error"]["message"], str)
    testcase.assertIsInstance(body["error"]["details"], list)
    if code:
        testcase.assertEqual(body["error"]["code"], code)
    return body["error"]


class ParserTests(SimpleTestCase):
    today = date(2026, 11, 27)  # a Friday

    def parse(self, text):
        return parse_task_text(text, self.today)

    def test_rent_example(self):
        r = self.parse("Remind me to pay rent on the 1st of every month")
        self.assertEqual(r["title"], "Pay rent")
        self.assertEqual(r["due_date"], date(2026, 12, 1))
        self.assertEqual(r["recurrence"], "monthly")
        self.assertEqual(r["description"], "Remind me to pay rent on the 1st of every month")

    def test_tomorrow(self):
        r = self.parse("buy milk tomorrow")
        self.assertEqual((r["title"], r["due_date"]), ("Buy milk", date(2026, 11, 28)))

    def test_weekday_on_same_weekday_means_next_week(self):
        self.assertEqual(self.parse("submit report by friday")["due_date"], date(2026, 12, 4))

    def test_ordinal_day_this_month_and_clamped(self):
        self.assertEqual(self.parse("call mom on the 30th")["due_date"], date(2026, 11, 30))
        self.assertEqual(self.parse("pay bills on the 31st")["due_date"], date(2026, 11, 30))  # Nov has 30 days
        self.assertEqual(self.parse("book on the 15th")["due_date"], date(2026, 12, 15))

    def test_month_name_rolls_to_next_year(self):
        self.assertEqual(self.parse("dentist on March 5")["due_date"], date(2027, 3, 5))

    def test_weekly_recurrence(self):
        r = self.parse("gym every monday")
        self.assertEqual((r["recurrence"], r["due_date"]), ("weekly on monday", date(2026, 11, 30)))

    def test_in_n_days_and_priority(self):
        self.assertEqual(self.parse("write blog in 3 days")["due_date"], date(2026, 11, 30))
        self.assertEqual(self.parse("urgent: fix bug")["priority"], "high")

    def test_no_date_no_recurrence(self):
        r = self.parse("just a plain task")
        self.assertEqual((r["title"], r["due_date"], r["recurrence"]), ("Just a plain task", None, None))

    def test_impossible_date_is_ignored(self):
        r = self.parse("file taxes on 2026-02-30")
        self.assertEqual((r["title"], r["due_date"]), ("File taxes", None))

    def test_every_n_weeks(self):
        self.assertEqual(self.parse("call Bob every 2 weeks")["recurrence"], "every 2 weeks")

    def test_breakdown_splits_on_and_and_commas(self):
        task = Task(title="Plan trip, book flights and pack bags", description="d", priority="high")
        items = break_down_task(task)
        self.assertEqual([i["title"] for i in items], ["Plan trip", "Book flights", "Pack bags"])
        self.assertTrue(all(i["priority"] == "high" for i in items))

    def test_breakdown_template_for_single_part(self):
        items = break_down_task(Task(title="Write report", description="d", priority="medium"))
        self.assertEqual([i["title"] for i in items], ["Plan: Write report", "Do: Write report", "Review: Write report"])


class ValidationTests(APITestCase):
    def post(self, **data):
        return self.client.post("/api/tasks/", data, format="json")

    def test_valid_create_with_defaults(self):
        r = self.post(title="A", description="B")
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.json()["completed"], r.json()["priority"], r.json()["due_date"]), (False, "medium", None))

    def test_empty_title_and_description(self):
        err = assert_error_shape(self, self.post(title="  ", description=""), 400, "VALIDATION_ERROR")
        self.assertEqual(err["message"], "Validation failed")
        self.assertIn({"field": "title", "issue": "must not be empty"}, err["details"])
        self.assertIn({"field": "description", "issue": "must not be empty"}, err["details"])

    def test_title_and_description_must_be_strings(self):
        for bad in (123, True, ["a"], {"a": 1}):
            err = assert_error_shape(self, self.post(title=bad, description="B"), 400)
            self.assertEqual(err["details"], [{"field": "title", "issue": "must be a string"}])

    def test_missing_fields(self):
        err = assert_error_shape(self, self.client.post("/api/tasks/", {}, format="json"), 400)
        self.assertIn({"field": "title", "issue": "is required"}, err["details"])

    def test_completed_must_be_boolean(self):
        for bad in ("yes", "true", 1, "x"):
            err = assert_error_shape(self, self.post(title="A", description="B", completed=bad), 400)
            self.assertEqual(err["details"][0]["field"], "completed")

    def test_due_date_must_be_a_real_date(self):
        for bad in ("2026-02-30", "30-02-2026", "tomorrow", "2026-13-01", 20260101):
            err = assert_error_shape(self, self.post(title="A", description="B", due_date=bad), 400)
            self.assertEqual(err["details"][0]["field"], "due_date", bad)
        self.assertEqual(self.post(title="A", description="B", due_date="2026-02-28").status_code, 201)
        self.assertEqual(self.post(title="A", description="B", due_date=None).status_code, 201)

    def test_priority_choices(self):
        err = assert_error_shape(self, self.post(title="A", description="B", priority="urgent"), 400)
        self.assertEqual(err["details"], [{"field": "priority", "issue": "must be one of low, medium, high"}])
        for ok in ("low", "medium", "high"):
            self.assertEqual(self.post(title="A", description="B", priority=ok).status_code, 201)

    def test_multiple_errors_reported_together(self):
        err = assert_error_shape(self, self.post(title="", description="", due_date="nope", priority="x"), 400)
        self.assertEqual({d["field"] for d in err["details"]}, {"title", "description", "due_date", "priority"})

    def test_body_that_is_not_an_object_or_not_json(self):
        assert_error_shape(self, self.client.post("/api/tasks/", [1, 2], format="json"), 400, "VALIDATION_ERROR")
        r = self.client.post("/api/tasks/", "{bad json", content_type="application/json")
        assert_error_shape(self, r, 400)

    def test_not_found_everywhere(self):
        for method, url in [("get", "/api/tasks/9999/"), ("put", "/api/tasks/9999/"), ("patch", "/api/tasks/9999/"),
                            ("delete", "/api/tasks/9999/"), ("get", "/api/tasks/abc/"),
                            ("get", "/api/tasks/9999/subtasks/"), ("post", "/api/tasks/9999/breakdown/")]:
            r = getattr(self.client, method)(url, {"title": "x", "description": "y"}, format="json")
            assert_error_shape(self, r, 404, "NOT_FOUND")

    def test_method_not_allowed_uses_the_same_shape(self):
        assert_error_shape(self, self.client.put("/api/tasks/", {}, format="json"), 405, "METHOD_NOT_ALLOWED")


class CrudTests(APITestCase):
    def make(self, **kw):
        kw.setdefault("title", "T")
        kw.setdefault("description", "D")
        return Task.objects.create(**kw)

    def test_retrieve_update_patch_delete(self):
        t = self.make()
        self.assertEqual(self.client.get(f"/api/tasks/{t.id}/").json()["title"], "T")
        r = self.client.put(f"/api/tasks/{t.id}/", {"title": "N", "description": "M", "priority": "high"}, format="json")
        self.assertEqual((r.status_code, r.json()["title"], r.json()["priority"]), (200, "N", "high"))
        r = self.client.patch(f"/api/tasks/{t.id}/", {"completed": True}, format="json")
        self.assertEqual((r.status_code, r.json()["completed"], r.json()["title"]), (200, True, "N"))
        assert_error_shape(self, self.client.put(f"/api/tasks/{t.id}/", {"title": ""}, format="json"), 400)
        assert_error_shape(self, self.client.patch(f"/api/tasks/{t.id}/", {"priority": "zzz"}, format="json"), 400)
        self.assertEqual(self.client.delete(f"/api/tasks/{t.id}/").status_code, 204)
        assert_error_shape(self, self.client.get(f"/api/tasks/{t.id}/"), 404)

    def test_filtering_search_ordering_pagination(self):
        for i in range(25):
            self.make(title=f"Task {i}", priority="high" if i % 5 == 0 else "low",
                      completed=i % 2 == 0, due_date=date(2026, 12, 1 + i % 20))
        page = self.client.get("/api/tasks/").json()
        self.assertEqual((page["count"], len(page["results"])), (25, 10))
        page3 = self.client.get("/api/tasks/?page=3").json()
        self.assertEqual(len(page3["results"]), 5)
        self.assertEqual(len(self.client.get("/api/tasks/?page_size=100").json()["results"]), 25)
        self.assertEqual(self.client.get("/api/tasks/?priority=high").json()["count"], 5)
        self.assertEqual(self.client.get("/api/tasks/?completed=true").json()["count"], 13)
        self.assertEqual(self.client.get("/api/tasks/?completed=false").json()["count"], 12)
        self.assertEqual(self.client.get("/api/tasks/?search=task 2").json()["count"], 6)  # 2, 20-24
        self.assertEqual(self.client.get("/api/tasks/?due_after=2026-12-18").json()["count"], 3)
        self.assertEqual(self.client.get("/api/tasks/?due_date=2026-12-01").json()["count"], 2)
        titles = [t["title"] for t in self.client.get("/api/tasks/?ordering=title&page_size=100").json()["results"]]
        self.assertEqual(titles, sorted(titles))

    def test_bad_query_params_use_the_error_shape(self):
        for url in ("/api/tasks/?priority=urgent", "/api/tasks/?completed=maybe", "/api/tasks/?due_before=nope",
                    "/api/tasks/?parent=abc", "/api/tasks/?ordering=bogus"):
            assert_error_shape(self, self.client.get(url), 400, "VALIDATION_ERROR")
        assert_error_shape(self, self.client.get("/api/tasks/?page=99"), 404, "NOT_FOUND")


class FromTextTests(APITestCase):
    def post(self, text="Remind me to pay rent on the 1st of every month", **kw):
        return self.client.post("/api/tasks/from-text/", {"text": text}, format="json", **kw)

    def test_creates_a_task(self):
        r = self.post()
        self.assertEqual(r.status_code, 201)
        body = r.json()
        self.assertEqual((body["title"], body["recurrence"]), ("Pay rent", "monthly"))
        self.assertTrue(Task.objects.filter(pk=body["id"]).exists())

    def test_text_validation(self):
        for bad in ({}, {"text": ""}, {"text": "   "}, {"text": 5.5}, {"text": "x" * 1001}):
            assert_error_shape(self, self.client.post("/api/tasks/from-text/", bad, format="json"), 400, "VALIDATION_ERROR")

    @override_settings(TASK_PARSER="tasks.tests.bad_parser")
    def test_invalid_parser_output_is_502_and_nothing_saved(self):
        err = assert_error_shape(self, self.post(), 502, "PARSER_OUTPUT_INVALID")
        self.assertEqual({d["field"] for d in err["details"]}, {"title", "due_date"})
        self.assertEqual(Task.objects.count(), 0)

    @override_settings(TASK_PARSER="tasks.tests.crashing_parser")
    def test_parser_exception_is_502(self):
        assert_error_shape(self, self.post(), 502, "PARSER_ERROR")
        self.assertEqual(Task.objects.count(), 0)

    @override_settings(TASK_PARSER="tasks.tests.unavailable_parser")
    def test_parser_unavailable_is_503(self):
        assert_error_shape(self, self.post(), 503, "SERVICE_UNAVAILABLE")

    def test_impossible_date_in_text_creates_a_task_without_a_due_date(self):
        r = self.post("file taxes on 2026-02-30")
        self.assertEqual((r.status_code, r.json()["due_date"]), (201, None))


class SubtaskTests(APITestCase):
    def setUp(self):
        self.parent = Task.objects.create(title="Plan trip, book flights and pack bags", description="d", priority="high")

    def test_create_and_list_subtasks(self):
        url = f"/api/tasks/{self.parent.id}/subtasks/"
        r = self.client.post(url, {"title": "Book", "description": "flights", "parent": 12345}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["parent"], self.parent.id)  # parent comes from the URL
        self.assertEqual(len(self.client.get(url).json()), 1)
        assert_error_shape(self, self.client.post(url, {"title": ""}, format="json"), 400, "VALIDATION_ERROR")

    def test_subtask_cannot_have_subtasks_or_breakdown(self):
        child = Task.objects.create(title="c", description="d", parent=self.parent)
        err = assert_error_shape(self, self.client.post(f"/api/tasks/{child.id}/subtasks/",
                                 {"title": "g", "description": "d"}, format="json"), 400)
        self.assertEqual(err["message"], "A subtask cannot have subtasks")
        assert_error_shape(self, self.client.post(f"/api/tasks/{child.id}/breakdown/"), 400)
        assert_error_shape(self, self.client.post("/api/tasks/", {"title": "g", "description": "d", "parent": child.id}, format="json"), 400)

    def test_breakdown_creates_subtasks(self):
        r = self.client.post(f"/api/tasks/{self.parent.id}/breakdown/")
        self.assertEqual(r.status_code, 201)
        self.assertEqual([t["title"] for t in r.json()], ["Plan trip", "Book flights", "Pack bags"])
        self.assertEqual(self.parent.subtasks.count(), 3)

    @override_settings(TASK_BREAKDOWN="tasks.tests.invalid_breakdown")
    def test_breakdown_saves_nothing_if_any_item_is_invalid(self):
        err = assert_error_shape(self, self.client.post(f"/api/tasks/{self.parent.id}/breakdown/"), 502, "BREAKDOWN_OUTPUT_INVALID")
        self.assertEqual(err["details"], [{"field": "subtasks[1].title", "issue": "must not be empty"}])
        self.assertEqual(self.parent.subtasks.count(), 0)

    def test_deleting_parent_deletes_subtasks(self):
        self.client.post(f"/api/tasks/{self.parent.id}/breakdown/")
        self.assertEqual(Task.objects.count(), 4)
        self.client.delete(f"/api/tasks/{self.parent.id}/")
        self.assertEqual(Task.objects.count(), 0)

    def test_cannot_make_a_task_with_subtasks_into_a_subtask(self):
        self.client.post(f"/api/tasks/{self.parent.id}/breakdown/")
        other = Task.objects.create(title="o", description="d")
        assert_error_shape(self, self.client.patch(f"/api/tasks/{self.parent.id}/", {"parent": other.id}, format="json"), 400)
        assert_error_shape(self, self.client.patch(f"/api/tasks/{other.id}/", {"parent": other.id}, format="json"), 400)


class IdempotencyTests(APITestCase):
    def setUp(self):
        idempotency.clear_store()

    def test_create_same_key_same_body_creates_one_row(self):
        h = {"HTTP_IDEMPOTENCY_KEY": "k-1"}
        body = {"title": "A", "description": "B"}
        first = self.client.post("/api/tasks/", body, format="json", **h)
        second = self.client.post("/api/tasks/", body, format="json", **h)
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(first.json(), second.json())
        self.assertEqual(second["Idempotent-Replayed"], "true")
        self.assertEqual(Task.objects.count(), 1)

    def test_same_key_different_body_is_422(self):
        h = {"HTTP_IDEMPOTENCY_KEY": "k-2"}
        self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json", **h)
        r = self.client.post("/api/tasks/", {"title": "DIFFERENT", "description": "B"}, format="json", **h)
        assert_error_shape(self, r, 422, "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(Task.objects.count(), 1)

    def test_same_key_on_another_endpoint_is_422(self):
        h = {"HTTP_IDEMPOTENCY_KEY": "k-3"}
        self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json", **h)
        r = self.client.post("/api/tasks/from-text/", {"text": "buy milk"}, format="json", **h)
        assert_error_shape(self, r, 422)

    def test_failed_requests_are_not_stored_so_the_client_can_fix_and_retry(self):
        h = {"HTTP_IDEMPOTENCY_KEY": "k-4"}
        bad = self.client.post("/api/tasks/", {"title": "", "description": "B"}, format="json", **h)
        assert_error_shape(self, bad, 400)
        good = self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json", **h)
        self.assertEqual(good.status_code, 201)
        self.assertEqual(Task.objects.count(), 1)

    def test_without_a_key_every_request_creates_a_row(self):
        for _ in range(2):
            self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json")
        self.assertEqual(Task.objects.count(), 2)

    @override_settings(TASK_PARSER="tasks.tests.counting_parser")
    def test_from_text_replay_does_not_call_the_parser_again(self):
        counting_parser.calls = 0
        h = {"HTTP_IDEMPOTENCY_KEY": "k-5"}
        a = self.client.post("/api/tasks/from-text/", {"text": "x"}, format="json", **h)
        b = self.client.post("/api/tasks/from-text/", {"text": "x"}, format="json", **h)
        self.assertEqual((a.status_code, b.status_code, a.json() == b.json()), (201, 201, True))
        self.assertEqual((counting_parser.calls, Task.objects.count()), (1, 1))

    def test_breakdown_replay_creates_subtasks_once(self):
        parent = Task.objects.create(title="One, two", description="d")
        h = {"HTTP_IDEMPOTENCY_KEY": "k-6"}
        self.client.post(f"/api/tasks/{parent.id}/breakdown/", **h)
        r = self.client.post(f"/api/tasks/{parent.id}/breakdown/", **h)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(parent.subtasks.count(), 2)


class DocsTests(APITestCase):
    def test_schema_and_docs_are_served(self):
        self.assertEqual(self.client.get("/api/schema/").status_code, 200)
        self.assertEqual(self.client.get("/api/docs/").status_code, 200)

import logging
from collections.abc import Mapping

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from .ai import ParserUnavailableError
from .errors import error_response, not_found_response, validation_error_response
from .filters import TaskFilter
from .idempotency import run_idempotent
from .models import Task
from .serializers import (
    ErrorResponseSerializer,
    FromTextSerializer,
    TaskFromTextResponseSerializer,
    TaskSerializer,
)

logger = logging.getLogger(__name__)

IDEMPOTENCY_KEY = OpenApiParameter(
    name="Idempotency-Key",
    type=str,
    location=OpenApiParameter.HEADER,
    required=False,
    description=(
        "Optional. Retrying with the same key and body returns the first response and creates nothing. "
        "Same key with a different body returns 422."
    ),
)
ERR = ErrorResponseSerializer


class TaskPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


@extend_schema_view(
    list=extend_schema(summary="List tasks (filter, search, order, paginate)", responses={200: TaskSerializer(many=True), 400: ERR}),
    retrieve=extend_schema(summary="Get a task", responses={200: TaskSerializer, 404: ERR}),
    create=extend_schema(
        summary="Create a task", request=TaskSerializer, parameters=[IDEMPOTENCY_KEY],
        responses={201: TaskSerializer, 400: ERR, 422: ERR},
    ),
    update=extend_schema(summary="Replace a task", request=TaskSerializer, responses={200: TaskSerializer, 400: ERR, 404: ERR}),
    partial_update=extend_schema(summary="Update part of a task", request=TaskSerializer, responses={200: TaskSerializer, 400: ERR, 404: ERR}),
    destroy=extend_schema(summary="Delete a task (and its subtasks)", responses={204: None, 404: ERR}),
)
class TaskViewSet(viewsets.ModelViewSet):
    serializer_class = TaskSerializer
    pagination_class = TaskPagination
    filterset_class = TaskFilter

    def get_queryset(self):
        return Task.objects.all().order_by("-created_at", "-id")

    # -- helpers -------------------------------------------------------------------
    @staticmethod
    def get_task(pk):
        """Return the task, or None if it does not exist (also for non-numeric ids)."""
        try:
            return Task.objects.get(pk=pk)
        except (Task.DoesNotExist, ValueError, TypeError, OverflowError):
            return None

    # -- CRUD (validation + errors handled explicitly, in our error shape) -----------
    def create(self, request, *args, **kwargs):
        def operation():
            serializer = TaskSerializer(data=request.data)
            if not serializer.is_valid():
                return validation_error_response(serializer.errors)
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        return run_idempotent(request, operation)

    def retrieve(self, request, *args, **kwargs):
        task = self.get_task(kwargs.get("pk"))
        if task is None:
            return not_found_response("Task")
        return Response(TaskSerializer(task).data)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)  # PATCH arrives here with partial=True
        task = self.get_task(kwargs.get("pk"))
        if task is None:
            return not_found_response("Task")
        serializer = TaskSerializer(task, data=request.data, partial=partial)
        if not serializer.is_valid():
            return validation_error_response(serializer.errors)
        serializer.save()
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        task = self.get_task(kwargs.get("pk"))
        if task is None:
            return not_found_response("Task")
        task.delete()  # subtasks are deleted too (on_delete=CASCADE)
        return Response(status=status.HTTP_204_NO_CONTENT)

    # -- natural-language creation --------------------------------------------------------
    @extend_schema(
        summary="Create a task from plain English",
        request=FromTextSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: TaskFromTextResponseSerializer, 400: ERR, 422: ERR, 502: ERR, 503: ERR},
    )
    @action(detail=False, methods=["post"], url_path="from-text")
    def from_text(self, request):
        def operation():
            body = FromTextSerializer(data=request.data)
            if not body.is_valid():
                return validation_error_response(body.errors)

            parser = import_string(settings.TASK_PARSER)  # swappable: rules now, LLM later
            try:
                parsed = parser(body.validated_data["text"], timezone.localdate())
            except ParserUnavailableError as exc:
                return error_response("SERVICE_UNAVAILABLE", str(exc) or "Parser is unavailable", [], 503)
            except Exception:
                logger.exception("parse_task_text failed")
                return error_response("PARSER_ERROR", "Could not parse the text", [], 502)

            if not isinstance(parsed, Mapping):
                return error_response("PARSER_ERROR", "Parser returned an unexpected result", [], 502)

            # Never trust the output: it goes through the same serializer as user input.
            data = {k: parsed[k] for k in ("title", "description", "due_date", "priority") if k in parsed}
            serializer = TaskSerializer(data=data)
            if not serializer.is_valid():
                return validation_error_response(
                    serializer.errors, status=502, code="PARSER_OUTPUT_INVALID",
                    message="Parser produced an invalid task",
                )
            serializer.save()

            recurrence = parsed.get("recurrence")
            payload = dict(serializer.data)
            payload["recurrence"] = str(recurrence) if recurrence else None  # not stored: the model has no field
            return Response(payload, status=status.HTTP_201_CREATED)

        return run_idempotent(request, operation)

    # -- subtasks -----------------------------------------------------------------------------
    @extend_schema(methods=["GET"], summary="List a task's subtasks", responses={200: TaskSerializer(many=True), 404: ERR})
    @extend_schema(
        methods=["POST"], summary="Create one subtask", request=TaskSerializer,
        responses={201: TaskSerializer, 400: ERR, 404: ERR},
    )
    @action(detail=True, methods=["get", "post"], url_path="subtasks")
    def subtasks(self, request, pk=None):
        task = self.get_task(pk)
        if task is None:
            return not_found_response("Task")

        if request.method == "GET":
            subtasks = task.subtasks.order_by("id")
            return Response(TaskSerializer(subtasks, many=True).data)

        if task.parent_id is not None:
            return error_response("INVALID_OPERATION", "A subtask cannot have subtasks", [], 400)

        data = request.data.copy() if isinstance(request.data, Mapping) else request.data
        if isinstance(data, Mapping):
            data["parent"] = task.pk  # the parent always comes from the URL
        serializer = TaskSerializer(data=data)
        if not serializer.is_valid():
            return validation_error_response(serializer.errors)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @extend_schema(
        summary="Break a task into subtasks",
        request=None,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: TaskSerializer(many=True), 400: ERR, 404: ERR, 422: ERR, 502: ERR},
    )
    @action(detail=True, methods=["post"], url_path="breakdown")
    def breakdown(self, request, pk=None):
        def operation():
            task = self.get_task(pk)
            if task is None:
                return not_found_response("Task")
            if task.parent_id is not None:
                return error_response("INVALID_OPERATION", "A subtask cannot be broken down", [], 400)

            breaker = import_string(settings.TASK_BREAKDOWN)
            try:
                items = breaker(task)
            except Exception:
                logger.exception("break_down_task failed")
                return error_response("BREAKDOWN_ERROR", "Could not break the task down", [], 502)
            if not isinstance(items, list):
                return error_response("BREAKDOWN_ERROR", "Breakdown returned an unexpected result", [], 502)

            # Validate EVERY item first; save nothing unless all are valid.
            serializers_, details = [], []
            for index, item in enumerate(items):
                data = {**item, "parent": task.pk} if isinstance(item, Mapping) else item
                serializer = TaskSerializer(data=data)
                if serializer.is_valid():
                    serializers_.append(serializer)
                else:
                    details.extend(validation_error_response(serializer.errors, prefix=f"subtasks[{index}]").data["error"]["details"])
            if details:
                return error_response("BREAKDOWN_OUTPUT_INVALID", "Breakdown produced invalid subtasks", details, 502)

            with transaction.atomic():
                created = [s.save() for s in serializers_]
            return Response(TaskSerializer(created, many=True).data, status=status.HTTP_201_CREATED)

        return run_idempotent(request, operation)

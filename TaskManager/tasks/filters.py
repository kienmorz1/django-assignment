import django_filters
from rest_framework import serializers

from .models import Task


class TaskFilter(django_filters.FilterSet):
    """?completed=true &priority=high &due_date=2026-12-01 &due_before=... &due_after=...
    &parent=<id>|none &search=text &ordering=-due_date"""

    completed = django_filters.ChoiceFilter(
        choices=[("true", "true"), ("false", "false")], method="filter_completed"
    )
    priority = django_filters.ChoiceFilter(choices=Task.Priority.choices)
    due_date = django_filters.DateFilter()
    due_before = django_filters.DateFilter(field_name="due_date", lookup_expr="lte")
    due_after = django_filters.DateFilter(field_name="due_date", lookup_expr="gte")
    parent = django_filters.CharFilter(method="filter_parent")
    search = django_filters.CharFilter(method="filter_search")
    ordering = django_filters.OrderingFilter(
        fields=(("created_at", "created_at"), ("due_date", "due_date"), ("title", "title"), ("priority", "priority"))
    )

    class Meta:
        model = Task
        fields = []

    def filter_completed(self, queryset, name, value):
        return queryset.filter(completed=(value == "true"))

    def filter_parent(self, queryset, name, value):
        if value.lower() == "none":
            return queryset.filter(parent__isnull=True)
        if value.isdigit():
            return queryset.filter(parent_id=int(value))
        raise serializers.ValidationError({"parent": "must be a task id or 'none'"})

    def filter_search(self, queryset, name, value):
        from django.db.models import Q

        return queryset.filter(Q(title__icontains=value) | Q(description__icontains=value))

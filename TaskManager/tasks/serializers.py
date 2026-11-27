from rest_framework import serializers

from .models import Task


class StrictBooleanField(serializers.BooleanField):
    """Only real JSON booleans: "true", 1, "yes" are rejected."""

    default_error_messages = {"invalid": "must be a boolean (true or false)"}

    def to_internal_value(self, data):
        if isinstance(data, bool):
            return data
        self.fail("invalid")


class StrictCharField(serializers.CharField):
    """Only real strings: numbers and booleans are rejected instead of being turned into text."""

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class TaskSerializer(serializers.ModelSerializer):
    title = StrictCharField(
        max_length=200,
        error_messages={"max_length": "must be at most 200 characters", "invalid": "must be a string"},
    )
    description = StrictCharField(error_messages={"invalid": "must be a string"})
    completed = StrictBooleanField(required=False, default=False)
    due_date = serializers.DateField(
        required=False,
        allow_null=True,
        error_messages={
            "invalid": "must be a valid date in YYYY-MM-DD format",
            "datetime": "must be a date (YYYY-MM-DD), not a datetime",
        },
    )
    priority = serializers.ChoiceField(
        choices=Task.Priority.choices,
        required=False,
        default=Task.Priority.MEDIUM,
        error_messages={"invalid_choice": "must be one of low, medium, high"},
    )
    parent = serializers.PrimaryKeyRelatedField(
        queryset=Task.objects.all(),
        required=False,
        allow_null=True,
        error_messages={"does_not_exist": "parent task does not exist", "incorrect_type": "must be a task id"},
    )
    subtasks = serializers.PrimaryKeyRelatedField(many=True, read_only=True)

    class Meta:
        model = Task
        fields = [
            "id", "title", "description", "completed", "due_date", "priority",
            "parent", "subtasks", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "subtasks", "created_at", "updated_at"]

    def validate(self, attrs):
        parent = attrs.get("parent")
        if parent is not None:
            if self.instance is not None and parent.pk == self.instance.pk:
                raise serializers.ValidationError({"parent": "a task cannot be its own parent"})
            if parent.parent_id is not None:
                raise serializers.ValidationError({"parent": "a subtask cannot have subtasks"})
            if self.instance is not None and self.instance.subtasks.exists():
                raise serializers.ValidationError({"parent": "a task that has subtasks cannot become a subtask"})
        return attrs


class FromTextSerializer(serializers.Serializer):
    text = StrictCharField(
        max_length=1000,
        error_messages={"max_length": "must be at most 1000 characters", "invalid": "must be a string"},
    )


class TaskFromTextResponseSerializer(TaskSerializer):
    """Documentation only: a task plus the recurrence the parser detected (not stored)."""

    recurrence = serializers.CharField(allow_null=True, read_only=True)

    class Meta(TaskSerializer.Meta):
        fields = TaskSerializer.Meta.fields + ["recurrence"]


# --- documentation-only serializers describing the error shape ---------------

class ErrorDetailSerializer(serializers.Serializer):
    field = serializers.CharField()
    issue = serializers.CharField()


class ErrorBodySerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    details = ErrorDetailSerializer(many=True)


class ErrorResponseSerializer(serializers.Serializer):
    error = ErrorBodySerializer()

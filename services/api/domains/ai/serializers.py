from rest_framework import serializers

from .models import GenerationJob


class GenerationJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = GenerationJob
        fields = [
            "id",
            "logical_task",
            "status",
            "attempt",
            "max_attempts",
            "output_payload",
            "last_error_code",
            "progress",
            "progress_message",
            "provider_task_id",
            "failure_type",
            "retryable",
            "created_at",
            "updated_at",
        ]

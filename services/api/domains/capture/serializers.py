from pathlib import Path

from rest_framework import serializers

from domains.ai.models import GenerationJob
from domains.ai.serializers import GenerationJobSerializer

from .models import AudioTranscript, CaptureAnswer, CaptureMedia, CaptureProfile, CaptureSession

ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "video/mp4",
    "video/quicktime",
    "audio/mpeg",
    "audio/mp4",
    "audio/wav",
    "audio/x-m4a",
}

CAPTURE_ANGLES = ["FRONT", "LEFT", "RIGHT", "BACK", "NAMEPLATE", "DETAIL", "PACKAGING"]
ALLOWED_CAPTURE_ANGLES = ["MAIN", *CAPTURE_ANGLES]


class CaptureSessionCreateSerializer(serializers.Serializer):
    profile = serializers.ChoiceField(choices=CaptureProfile.choices)


class CaptureMediaSerializer(serializers.ModelSerializer):
    class Meta:
        model = CaptureMedia
        fields = [
            "id",
            "media_type",
            "original_filename",
            "mime_type",
            "checksum",
            "upload_completed",
            "metadata",
            "created_at",
        ]


class CaptureSessionSerializer(serializers.ModelSerializer):
    media = CaptureMediaSerializer(many=True, read_only=True)
    answers = serializers.SerializerMethodField()
    transcripts = serializers.SerializerMethodField()
    product_id = serializers.SerializerMethodField()
    latest_job = serializers.SerializerMethodField()

    class Meta:
        model = CaptureSession
        fields = [
            "id",
            "profile",
            "status",
            "candidate_category",
            "blocking_questions_asked",
            "critical_fields_score",
            "finalized_at",
            "product_id",
            "latest_job",
            "media",
            "answers",
            "transcripts",
            "created_at",
            "updated_at",
        ]

    def get_product_id(self, session):
        return str(session.product.id) if hasattr(session, "product") else None

    def get_latest_job(self, session):
        job = (
            GenerationJob.objects.filter(
                organization_id=session.organization_id,
                input_payload__capture_session_id=str(session.id),
            )
            .order_by("-created_at")
            .first()
        )
        return GenerationJobSerializer(job).data if job else None

    def get_answers(self, session):
        return CaptureAnswerSerializer(session.answers.all(), many=True).data

    def get_transcripts(self, session):
        return AudioTranscriptSerializer(session.transcripts.all(), many=True).data


class MediaPresignSerializer(serializers.Serializer):
    media_type = serializers.ChoiceField(choices=["IMAGE", "VIDEO", "AUDIO"])
    capture_angle = serializers.ChoiceField(
        choices=ALLOWED_CAPTURE_ANGLES,
        required=False,
        allow_blank=True,
    )
    subject_x = serializers.FloatField(min_value=0, max_value=1, required=False)
    subject_y = serializers.FloatField(min_value=0, max_value=1, required=False)
    subject_left = serializers.FloatField(min_value=0, max_value=1, required=False)
    subject_top = serializers.FloatField(min_value=0, max_value=1, required=False)
    subject_right = serializers.FloatField(min_value=0, max_value=1, required=False)
    subject_bottom = serializers.FloatField(min_value=0, max_value=1, required=False)
    filename = serializers.CharField(max_length=255)
    mime_type = serializers.ChoiceField(choices=sorted(ALLOWED_MIME_TYPES))
    checksum = serializers.RegexField(r"^[a-fA-F0-9]{64}$")

    def validate(self, attrs):
        has_x = "subject_x" in attrs
        has_y = "subject_y" in attrs
        if has_x != has_y:
            raise serializers.ValidationError("主体坐标必须同时包含 X 和 Y。")
        box_fields = ["subject_left", "subject_top", "subject_right", "subject_bottom"]
        supplied_box_fields = [field for field in box_fields if field in attrs]
        if supplied_box_fields and len(supplied_box_fields) != len(box_fields):
            raise serializers.ValidationError("主体边界框必须同时包含左、上、右、下坐标。")
        if supplied_box_fields:
            if attrs["subject_left"] >= attrs["subject_right"]:
                raise serializers.ValidationError("主体边界框的右坐标必须大于左坐标。")
            if attrs["subject_top"] >= attrs["subject_bottom"]:
                raise serializers.ValidationError("主体边界框的下坐标必须大于上坐标。")
        if has_x and supplied_box_fields:
            raise serializers.ValidationError("主体十字线和边界框只能选择一种。")
        return attrs

    def validate_filename(self, value: str) -> str:
        filename = Path(value).name
        if filename in {"", ".", ".."}:
            raise serializers.ValidationError("文件名无效。")
        return filename


class BatchObjectLocalizationSerializer(serializers.Serializer):
    image = serializers.FileField()
    mime_type = serializers.ChoiceField(choices=["image/jpeg", "image/png", "image/webp"])
    checksum = serializers.RegexField(r"^[a-fA-F0-9]{64}$")
    auto_merge = serializers.BooleanField(default=True)


class BatchExactGroupingSerializer(serializers.Serializer):
    image = serializers.FileField()
    mime_type = serializers.ChoiceField(choices=["image/jpeg", "image/png", "image/webp"])
    checksum = serializers.RegexField(r"^[a-fA-F0-9]{64}$")
    localization_job_id = serializers.UUIDField()


class MediaCompleteSerializer(serializers.Serializer):
    media_id = serializers.UUIDField()
    size_bytes = serializers.IntegerField(min_value=1)


class CaptureAnswerSerializer(serializers.ModelSerializer):
    class Meta:
        model = CaptureAnswer
        exclude = ["organization", "session", "answered_by"]


class CaptureAnswerInputSerializer(serializers.Serializer):
    question_key = serializers.SlugField(max_length=120)
    question_text = serializers.CharField()
    answer_text = serializers.CharField(required=False, allow_blank=True)
    marked_unknown = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if not attrs.get("answer_text", "").strip() and not attrs.get("marked_unknown"):
            raise serializers.ValidationError("必须填写答案或标记为未知。")
        return attrs


class AudioTranscriptSerializer(serializers.ModelSerializer):
    class Meta:
        model = AudioTranscript
        exclude = ["organization", "session"]

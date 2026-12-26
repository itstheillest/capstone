import hashlib
from rest_framework import serializers, status, viewsets
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.decorators import action
from drf_spectacular.utils import extend_schema, inline_serializer
from django.db import transaction

from audit.models import AuditLog
from .models import GroundTruthReview, ImageSubmission, ResultFeedback
from .serializers import (
    GroundTruthReviewSerializer,
    ImageSubmissionSerializer,
    ResultFeedbackSerializer,
)
from .tasks import process_submission_task, retry_fact_check_task

from PIL import Image, UnidentifiedImageError


class ImageSubmissionViewSet(viewsets.ModelViewSet):
    queryset = (
        ImageSubmission.objects
        .select_related("exif", "forensic_analysis", "report")
        .prefetch_related(
            "faces",
            "tags",
            "reverse_matches",
            "fact_check_references",
            "report__legal_mappings__provision",
        )
        .order_by("-submitted_at")
    )
    serializer_class = ImageSubmissionSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        queryset = super().get_queryset()
        if not self.request.user.is_authenticated:
            return queryset.none()
        if self.request.user.is_staff:
            return queryset
        return queryset.filter(submitted_by=self.request.user)

    @extend_schema(
        request={
            "multipart/form-data": inline_serializer(
                name="ImageUploadRequest",
                fields={
                    "image": serializers.FileField(),
                },
            )
        }
    )

    def create(self, request, *args, **kwargs):
        uploaded_file = request.FILES.get("image")
        if not uploaded_file:
            return Response({"error": "No image file provided."}, status=status.HTTP_400_BAD_REQUEST)

        allowed_formats = {"PNG", "JPEG", "WEBP"}

        try:
            uploaded_file.seek(0)
            with Image.open(uploaded_file) as image:
                if image.format not in allowed_formats:
                    return Response(
                        {
                            "error": (
                                "Unsupported image format. "
                                "Please upload a PNG, JPG, or WEBP image."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                image.verify()

            # Image.verify() reads the file; reset it before hashing and saving.
            uploaded_file.seek(0)

        except (UnidentifiedImageError, OSError, ValueError):
            uploaded_file.seek(0)
            return Response(
                {"error": "The uploaded file is not a valid image."},
                status=status.HTTP_400_BAD_REQUEST,
            )   
            
        hasher = hashlib.sha256()
        for chunk in uploaded_file.chunks():
            hasher.update(chunk)
        sha256_hash = hasher.hexdigest()

        actor = request.user if request.user.is_authenticated else None
        actor_id = str(actor.id) if actor else None

        existing_any = ImageSubmission.objects.filter(sha256_hash=sha256_hash).first()
        if (
            existing_any
            and not request.user.is_staff
            and existing_any.submitted_by_id != request.user.id
        ):
            return Response(
                {"detail": "Unable to create a new submission for this image."},
                status=status.HTTP_409_CONFLICT,
            )

        existing = self.get_queryset().filter(sha256_hash=sha256_hash).first()

        if existing:
            if existing.status == ImageSubmission.Status.FAILED:
                # The previous attempt may have deleted its temporary image.
                # Reattach the file the user just uploaded.
                existing.image.save(
                    uploaded_file.name,
                    uploaded_file,
                    save=False,
                )
                existing.status = ImageSubmission.Status.PENDING
                existing.save(update_fields=["image", "status"])

                process_submission_task.delay(
                    str(existing.id),
                    actor_id=actor_id,
                )

            serializer = self.get_serializer(existing)
            return Response(
                {"message": "Image already analyzed.", "data": serializer.data},
                status=status.HTTP_200_OK,
            )

        submission = ImageSubmission.objects.create(
            submitted_by=actor,
            image=uploaded_file,
            sha256_hash=sha256_hash,
            original_filename=uploaded_file.name,
            file_size_bytes=uploaded_file.size,
            mime_type=uploaded_file.content_type or "image/png",
            status=ImageSubmission.Status.PENDING,
        )

        AuditLog.objects.create(
            submission=submission,
            actor=actor,
            action_type=AuditLog.ActionType.UPLOAD,
            details={"filename": submission.original_filename, "size_bytes": submission.file_size_bytes},
            ip_address=request.META.get("REMOTE_ADDR"),
        )

        process_submission_task.delay(str(submission.id), actor_id=actor_id)
        submission.refresh_from_db()

        serializer = self.get_serializer(submission)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="retry-fact-check")
    def retry_fact_check(self, request, pk=None):
        submission = self.get_object()

        if submission.status != ImageSubmission.Status.COMPLETED:
            return Response(
                {"detail": "Fact-check retry is available after analysis completes."},
                status=status.HTTP_409_CONFLICT,
            )

        claim_text = request.data.get("claim_text", submission.extracted_text)
        if not isinstance(claim_text, str):
            return Response(
                {"detail": "Claim text must be plain text."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        claim_text = claim_text.strip()
        if not claim_text:
            return Response(
                {"detail": "Enter or correct claim text before searching."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(claim_text) > 500:
            return Response(
                {"detail": "Claim text must be 500 characters or fewer."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            # Lock this submission so two clicks can't queue two retries.
            locked_submission = ImageSubmission.objects.select_for_update().get(
                pk=submission.pk
            )

            latest_log = locked_submission.audit_logs.filter(
                action_type=AuditLog.ActionType.FACT_CHECK
            ).order_by("-timestamp").first()
            latest_status = (latest_log.details or {}).get("fact_check_status")

            if latest_status == "pending":
                return Response(
                    {"detail": "A fact-check retry is already running."},
                    status=status.HTTP_409_CONFLICT,
                )

            AuditLog.objects.create(
                submission=submission,
                actor=request.user if request.user.is_authenticated else None,
                action_type=AuditLog.ActionType.FACT_CHECK,
                details={
                    "fact_check_status": "pending",
                    "fact_checks_found": 0,
                    "claim_query": claim_text,
                },
            )

            transaction.on_commit(
                lambda: retry_fact_check_task.delay(str(submission.id), claim_text)
            )

        return Response(
            {"status": "pending"},
            status=status.HTTP_202_ACCEPTED,
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="feedback",
        permission_classes=[IsAuthenticated],
    )
    @extend_schema(request=ResultFeedbackSerializer)
    def feedback(self, request, pk=None):
        submission = self.get_object()
        if submission.status != ImageSubmission.Status.COMPLETED:
            return Response(
                {"detail": "Feedback is available after analysis completes."},
                status=status.HTTP_409_CONFLICT,
            )

        serializer = ResultFeedbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        displayed_verdict = (
            submission.report.overall_verdict
            if hasattr(submission, "report")
            else submission.forensic_analysis.verdict
        )
        feedback, created = ResultFeedback.objects.update_or_create(
            submission=submission,
            user=request.user,
            defaults={
                **serializer.validated_data,
                "displayed_verdict": displayed_verdict,
            },
        )
        return Response(
            {"response": feedback.response, "updated": not created},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="ground-truth",
        permission_classes=[IsAdminUser],
    )
    @extend_schema(request=GroundTruthReviewSerializer)
    def ground_truth(self, request, pk=None):
        submission = self.get_object()
        if submission.status != ImageSubmission.Status.COMPLETED:
            return Response(
                {"detail": "Ground truth can be recorded after analysis completes."},
                status=status.HTTP_409_CONFLICT,
            )

        serializer = GroundTruthReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        analysis = submission.forensic_analysis
        displayed_verdict = (
            submission.report.overall_verdict
            if hasattr(submission, "report")
            else analysis.verdict
        )
        review, created = GroundTruthReview.objects.update_or_create(
            submission=submission,
            defaults={
                "actual_label": serializer.validated_data["actual_label"],
                "notes": serializer.validated_data.get("notes", ""),
                "predicted_label": displayed_verdict,
                "model_name": analysis.model_name,
                "model_version": analysis.model_version,
                "reviewed_by": request.user,
            },
        )
        return Response(
            {"actual_label": review.actual_label, "updated": not created},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

from collections import defaultdict
from datetime import timedelta
from statistics import median

from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import GroundTruthReview, ImageSubmission, ResultFeedback


@staff_member_required
def analytics_dashboard(request):
    return render(request, "analytics.html")


class AnalyticsSummaryView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        today = timezone.localdate()
        start_text = request.query_params.get("start")
        end_text = request.query_params.get("end")
        start = parse_date(start_text) if start_text else today - timedelta(days=29)
        end = parse_date(end_text) if end_text else today
        if start is None or end is None:
            return Response({"detail": "Dates must use YYYY-MM-DD format."}, status=400)
        if start > end:
            return Response({"detail": "Start date must not be after end date."}, status=400)

        reviews = list(
            GroundTruthReview.objects.filter(
                reviewed_at__date__gte=start,
                reviewed_at__date__lte=end,
            ).values(
                "actual_label", "predicted_label", "model_name", "model_version", "reviewed_at"
            )
        )
        feedback_rows = list(
            ResultFeedback.objects.filter(
                created_at__date__gte=start,
                created_at__date__lte=end,
            ).values("response", "created_at")
        )

        labels = ("authentic", "manipulated")
        predictions = (*labels, "inconclusive")
        confusion = {
            actual: {
                predicted: sum(
                    1 for row in reviews
                    if row["actual_label"] == actual and row["predicted_label"] == predicted
                )
                for predicted in predictions
            }
            for actual in labels
        }
        total = len(reviews)
        decided = sum(
            row["predicted_label"] in labels for row in reviews
        )
        correct = sum(
            row["actual_label"] == row["predicted_label"] for row in reviews
        )
        decided_correct = sum(
            row["actual_label"] == row["predicted_label"]
            for row in reviews
            if row["predicted_label"] in labels
        )

        def ratio(numerator, denominator):
            return round(numerator / denominator, 4) if denominator else None

        class_metrics = {}
        for label in labels:
            true_positive = confusion[label][label]
            false_positive = sum(confusion[other][label] for other in labels if other != label)
            false_negative = sum(
                confusion[label][other] for other in predictions if other != label
            )
            precision = ratio(true_positive, true_positive + false_positive)
            recall = ratio(true_positive, true_positive + false_negative)
            f1 = (
                round(2 * precision * recall / (precision + recall), 4)
                if precision is not None and recall is not None and precision + recall
                else None
            )
            class_metrics[label] = {
                "precision": precision,
                "recall": recall,
                "f1": f1,
            }

        feedback_counts = {
            response: sum(row["response"] == response for row in feedback_rows)
            for response in ResultFeedback.Response.values
        }
        decisive_feedback = feedback_counts["correct"] + feedback_counts["incorrect"]

        submissions = ImageSubmission.objects.filter(
            submitted_at__date__gte=start,
            submitted_at__date__lte=end,
        )
        status_counts = {
            row["status"]: row["count"]
            for row in submissions.values("status").annotate(count=Count("id"))
        }
        elapsed_seconds = [
            (completed - submitted).total_seconds()
            for submitted, completed in submissions.filter(
                status=ImageSubmission.Status.COMPLETED,
                completed_at__isnull=False,
            ).values_list("submitted_at", "completed_at")
        ]

        timeline = defaultdict(lambda: {"reviewed_cases": 0, "feedback_responses": 0})
        for row in reviews:
            timeline[row["reviewed_at"].date().isoformat()]["reviewed_cases"] += 1
        for row in feedback_rows:
            timeline[row["created_at"].date().isoformat()]["feedback_responses"] += 1

        model_versions = sorted({
            f"{row['model_name']} ({row['model_version']})" for row in reviews
        })
        return Response({
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "accuracy": {
                "reviewed_cases": total,
                "strict_accuracy": ratio(correct, total),
                "coverage": ratio(decided, total),
                "decided_case_accuracy": ratio(decided_correct, decided),
                "confusion_matrix": confusion,
                "by_class": class_metrics,
                "model_versions": model_versions,
                "inconclusive_predictions": total - decided,
            },
            "user_feedback": {
                "total_responses": len(feedback_rows),
                "counts": feedback_counts,
                "perceived_correctness_agreement": ratio(
                    feedback_counts["correct"], decisive_feedback
                ),
            },
            "operations": {
                "submitted": sum(status_counts.values()),
                "completed": status_counts.get(ImageSubmission.Status.COMPLETED, 0),
                "failed": status_counts.get(ImageSubmission.Status.FAILED, 0),
                "median_processing_seconds": (
                    round(median(elapsed_seconds), 2) if elapsed_seconds else None
                ),
            },
            "timeline": [
                {"date": day, **values}
                for day, values in sorted(timeline.items())
            ],
        })

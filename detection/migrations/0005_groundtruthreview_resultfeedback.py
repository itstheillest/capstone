import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("detection", "0004_imagesubmission_extracted_text_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="GroundTruthReview",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("actual_label", models.CharField(choices=[("authentic", "Authentic"), ("manipulated", "Manipulated")], max_length=20)),
                ("predicted_label", models.CharField(max_length=20)),
                ("model_name", models.CharField(max_length=100)),
                ("model_version", models.CharField(max_length=50)),
                ("reviewed_at", models.DateTimeField(auto_now_add=True)),
                ("notes", models.TextField(blank=True)),
                ("reviewed_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
                ("submission", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="ground_truth_review", to="detection.imagesubmission")),
            ],
        ),
        migrations.CreateModel(
            name="ResultFeedback",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("displayed_verdict", models.CharField(max_length=30)),
                ("response", models.CharField(choices=[("correct", "Looks correct"), ("incorrect", "Seems incorrect"), ("unsure", "Can't tell")], max_length=20)),
                ("suggested_verdict", models.CharField(blank=True, max_length=30)),
                ("comment", models.TextField(blank=True, max_length=1000)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("submission", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="user_feedback", to="detection.imagesubmission")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="pixifai_feedback", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddIndex(
            model_name="groundtruthreview",
            index=models.Index(fields=["reviewed_at", "actual_label"], name="detection_g_reviewe_04fa83_idx"),
        ),
        migrations.AddIndex(
            model_name="groundtruthreview",
            index=models.Index(fields=["model_name", "model_version"], name="detection_g_model_n_43d6e5_idx"),
        ),
        migrations.AddConstraint(
            model_name="resultfeedback",
            constraint=models.UniqueConstraint(fields=("submission", "user"), name="one_feedback_per_user_per_submission"),
        ),
        migrations.AddIndex(
            model_name="resultfeedback",
            index=models.Index(fields=["response", "created_at"], name="detection_r_respons_f1f404_idx"),
        ),
    ]

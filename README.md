# PixifAI

PixifAI is an academic prototype for reviewing uploaded images. It combines image-forensic signals, image provenance checks, OCR, face and object detection, reverse-image search, fact-check references, and a rule-based Philippine legal mapping layer.

The application is a **decision-support tool**, not proof that an image is authentic or manipulated, a substitute for human review, or legal advice. Results can be incomplete or incorrect. Treat model scores, metadata, matches, and legal mappings as leads for an analyst to review.

## Current capabilities

- Django dashboard with sign-in and account registration.
- JWT-based REST API with OpenAPI/Swagger documentation.
- Asynchronous analysis using Celery and Redis, with PostgreSQL storage in Docker Compose.
- EXIF and image-container metadata extraction, including C2PA manifest inspection and AI-generation markers.
- OCR of text visible in an image using Tesseract's Tagalog and English language data.
- EfficientNet-B0 AI-versus-real classifier when its checkpoint is available, plus ELA and spectral heuristics.
- Teachable Machine image-classifier assessment, shown separately from the primary forensic verdict.
- Face detection and YOLO-based object tagging.
- Reverse-image matching through Google Cloud Vision when configured, with SerpApi Google Lens as a fallback.
- User-triggered published fact-check search through Google Fact Check Tools when configured. The user reviews and can correct or shorten the OCR draft before searching; without an API key, the lookup is unavailable.
- Rule-based legal mapping backed by seeded `LegalProvision` records. Enacted provisions and pending bills are represented separately.
- Audit records for image processing and user-triggered claim lookups.
- Source-image deletion after processing; analysis records remain in the database.

## How processing works

```mermaid
flowchart LR
    Browser -->|upload image| Web[Django / Gunicorn]
    Browser -->|review OCR and request claim search| Web
    Web --> DB[(PostgreSQL)]
    Web -->|queue tasks| Redis[(Redis broker)]
    Redis --> Worker[Celery worker]
    Worker --> Analysis[OCR, EXIF/C2PA, forensic and Teachable Machine classifiers, face/object detection]
    Analysis --> ImageSearch[Reverse-image provider]
    Worker -->|user-triggered claim search| FactCheck[Google Fact Check Tools]
    Analysis --> Legal[Rule-based legal mapping]
    Analysis --> DB
    Worker --> DB
    Beat[Celery Beat] --> Worker
```

1. An authenticated user uploads an image to `POST /api/submissions/`.
2. Django verifies the uploaded file is a readable PNG, JPEG, or WebP image, calculates its SHA-256 hash, creates or checks the submission record, and queues analysis.
3. The Celery worker extracts metadata and text, checks C2PA provenance, runs forensic and visual analysis, and creates tags and a report. OCR tries Tagalog and English with two page-layout modes and selects the candidate with higher confidence. When enabled, the Teachable Machine classifier also produces a separate assessment; it does not replace the primary forensic verdict.
4. Reverse-image matching runs during analysis. A fact-check lookup does not run automatically: the user reviews and edits the OCR draft, then requests a published claim review. Legal-mapping results are attached when available.
5. The submission status becomes `completed` or `failed`. After processing, the original upload is removed; the report, OCR text, metadata, audit trail, image matches, and any requested fact-check references remain in the database.

## Database schema

The application data is stored in PostgreSQL when `USE_POSTGRES=1`; local development can use SQLite. The following diagram shows PixifAI's application tables and relationships. Django's built-in authentication, session, and migration tables are omitted.

```mermaid
erDiagram
    USER ||--o{ IMAGE_SUBMISSION : submits
    USER ||--o{ DETECTION_REPORT : reviews
    USER ||--o{ AUDIT_LOG : performs
    IMAGE_SUBMISSION ||--o| EXIF_METADATA : has
    IMAGE_SUBMISSION ||--o| FORENSIC_ANALYSIS : analyzed_by
    IMAGE_SUBMISSION ||--o| DETECTION_REPORT : produces
    IMAGE_SUBMISSION ||--o{ FACE_DETECTION : detects
    IMAGE_SUBMISSION ||--o{ TAGGING_RESULT : tags
    IMAGE_SUBMISSION ||--o{ REVERSE_IMAGE_MATCH : finds
    IMAGE_SUBMISSION ||--o{ FACT_CHECK_REFERENCE : relates_to
    IMAGE_SUBMISSION ||--o{ AUDIT_LOG : records
    DETECTION_REPORT ||--o{ LEGAL_MAPPING : maps
    LEGAL_PROVISION ||--o{ LEGAL_MAPPING : references
```

| Entity | Purpose and key relationships |
| --- | --- |
| `accounts.User` | Custom Django user with role, agency, and reviewer-verification fields. Users may submit images, review reports, and act on audit events. |
| `detection.ImageSubmission` | Central record for each image submission: UUID, submitter, unique SHA-256 hash, file details, processing status and timestamps, and OCR text/status/confidence. |
| `detection.ExifMetadata` | One-to-one metadata and provenance record per submission, including raw JSON, camera/software fields, capture time, GPS, and discrepancy notes. |
| `detection.ForensicAnalysis` | One-to-one forensic result containing model/version, score, verdict, anomaly data, and processing time. Teachable Machine assessment data is recorded in the related audit log. |
| `detection.DetectionReport` | One-to-one aggregate report and review state for a submission; may be reviewed by a user and has legal mappings. |
| `detection.FaceDetection` | Zero or more face detections per submission; `(submission, face_index)` is unique. |
| `detection.TaggingResult` | Zero or more rule-based tags per submission. |
| `detection.ReverseImageMatch` | Zero or more reverse-image source matches per submission. |
| `detection.FactCheckReference` | Zero or more published claim-review references per submission. |
| `legalmap.LegalProvision` | Seeded Philippine law or bill provision; `(law_number, section)` is unique. |
| `legalmap.LegalMapping` | Join entity connecting a report and provision, with trigger condition and notes; `(report, provision, trigger_condition)` is unique. |
| `audit.AuditLog` | Timestamped action and JSON details linked to a submission and optional user. Keeps the record if the related submission or user is deleted. |

Submission deletion cascades to its analysis and result records; deleting its user leaves the submission and sets `submitted_by` to null. Deleting a user orphans their audit/review attribution by setting the user reference to null. A legal provision cannot be deleted while legal mappings reference it. The original uploaded image file is deleted after processing, while its submission row and derived analysis data remain. Redis is used for Celery queues and is not part of this relational schema.
## Technology

- Python 3.12, Django 6, Django REST Framework
- PostgreSQL 16, Redis 7, Celery 5, Celery Beat
- PyTorch / TorchVision, EfficientNet-B0, Teachable Machine TensorFlow Lite model via LiteRT, Ultralytics YOLO, OpenCV, Pillow
- ExifTool, Tesseract OCR, C2PA Python SDK
- SimpleJWT, drf-spectacular, WhiteNoise, Gunicorn
- Docker and Docker Compose

## Run locally with Docker Compose

### Prerequisites

- Docker Desktop with Docker Compose
- PowerShell on Windows, or a shell that can run Docker Compose

### 1. Create local environment settings

From the project folder:

```powershell
Copy-Item "env example" ".env"
```

Edit `.env` and set your own Django secret, PostgreSQL password, and Redis password. For the Docker Compose setup, use:

```dotenv
DEBUG=1
ALLOWED_HOSTS=localhost,127.0.0.1
USE_POSTGRES=1
POSTGRES_HOST=db
CELERY_TASK_ALWAYS_EAGER=0
C2PA_TRUST_ANCHORS_PATH=/app/config/c2pa_anchors.pem
```

Docker Compose supplies the database and Redis service settings to the containers. Keep `CELERY_TASK_ALWAYS_EAGER=0` so uploads are processed by the separate worker. Do not use development settings or example passwords on a server reachable by other people. Avoid a literal `$` in Compose-interpolated secret values unless escaped correctly.

External services are optional:

| Setting | Purpose |
| --- | --- |
| `SERPAPI_API_KEY` | Google Lens reverse-image search fallback |
| `FACT_CHECK_API_KEY` | Google Fact Check Tools API |
| `GOOGLE_APPLICATION_CREDENTIALS` | Container path to a Google Cloud service-account JSON file, if using Google Cloud Vision |
| `C2PA_TRUST_ANCHORS_PATH` | Trust-anchor PEM file used to validate C2PA signatures |

The Teachable Machine assessment is enabled with `TEACHABLE_MACHINE_ENABLED=true`. It requires the exported image model at `model_weights/teachable_machine/model_unquant.tflite` and its `labels.txt` alongside it. The Celery worker loads these files from the project directory; the model result is displayed separately from the primary forensic verdict.

The Compose file includes a read-only mount for a local Google service-account file. If using Google Cloud Vision, ensure the mount and `GOOGLE_APPLICATION_CREDENTIALS` point to the same container path. Never commit service-account JSON files or API keys. Without a configured image-search provider, reverse-image results may be empty. Without `FACT_CHECK_API_KEY`, published fact-check search reports `unavailable`.

### 2. Build and start the services

```powershell
docker compose up --build -d
docker compose ps
```

The `web` container applies database migrations and collects static files during startup. Compose starts PostgreSQL, Redis, the Django/Gunicorn web service, a Celery worker, and Celery Beat.

Create an administrator account:

```powershell
docker compose exec web python manage.py createsuperuser
```

Populate the legal-reference table before demonstrating legal mappings:

```powershell
docker compose exec web python manage.py seed_legal_provisions
```

Legal references and bill statuses are maintained as project data. Verify them against current authoritative sources before presenting them.

Open:

- Dashboard: [http://localhost:8000/](http://localhost:8000/)
- Sign-in: [http://localhost:8000/signin/](http://localhost:8000/signin/)
- Admin: [http://localhost:8000/admin/](http://localhost:8000/admin/)
- Swagger UI: [http://localhost:8000/api/docs/](http://localhost:8000/api/docs/)
- OpenAPI schema: [http://localhost:8000/api/schema/](http://localhost:8000/api/schema/)

### Useful Docker commands

```powershell
docker compose logs -f web
docker compose logs -f celery
docker compose logs -f celery-beat
docker compose down
```

`docker compose down` stops and removes containers while retaining named database and Redis volumes. Adding `-v` removes those volumes and their stored data.

## Authentication

The dashboard requires sign-in. Registration is available through `POST /api/accounts/register/` with `username`, `email`, `password`, and `password_confirm`. The token endpoint accepts a username or email:

```http
POST /api/token/
Content-Type: application/json

{
  "username": "analyst@example.org",
  "password": "your-password"
}
```

Use the returned access token in API requests:

```http
Authorization: Bearer <access-token>
```

Refresh tokens with `POST /api/token/refresh/`. The API uses authenticated permissions by default; schema/docs, registration, and the legal-provisions listing have public access.

## API overview

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `POST` | `/api/accounts/register/` | Register an analyst account |
| `POST` | `/api/token/` | Obtain JWT access and refresh tokens |
| `POST` | `/api/token/refresh/` | Refresh an access token |
| `POST` | `/api/token/verify/` | Verify a token |
| `POST` | `/api/accounts/logout/` | Clear the browser session |
| `GET`, `POST` | `/api/submissions/` | List submissions or upload an image |
| `GET` | `/api/submissions/{id}/` | Retrieve submission status and analysis |
| `POST` | `/api/submissions/{id}/retry-fact-check/` | Start a user-triggered published fact-check lookup using reviewed claim text |
| `GET` | `/api/legalmap/provisions/` | List seeded legal provisions |
| `GET` | `/api/legalmap/report/{id}/` | Retrieve a mapped legal-report summary |
| `GET` | `/api/legalmap/mappings/{id}/` | Retrieve mappings for a report |
| `GET` | `/api/schema/`, `/api/docs/` | OpenAPI schema and Swagger UI |

Uploads use `multipart/form-data` with an `image` field. The server checks the actual image format and rejects invalid files; supported formats are PNG, JPEG, and WebP. A new upload returns a submission UUID; poll its detail endpoint every few seconds until `status` is `completed` or `failed`. Back off when the API returns HTTP 429. A duplicate SHA-256 upload may return the existing analysis instead of creating a new one.

After analysis completes, the submission response includes `extracted_text`, `ocr_status`, and `fact_check_status`. Review or edit the OCR text, then submit a claim lookup request with JSON. Claim text is required and limited to 500 characters:

```http
POST /api/submissions/{id}/retry-fact-check/
Content-Type: application/json
Authorization: Bearer <access-token>

{
  "claim_text": "The user-reviewed claim to search for"
}
```

The lookup is asynchronous. Its status is available from the submission detail endpoint: `not_searched`, `pending`, `found`, `no_results`, or `unavailable`. Reverse-image matches and published fact-check reviews are separate result types. A reverse-image match only indicates that the image or a similar image appears at a source URL; it does not verify the text of a claim.

## Data retention and external services

The Celery task deletes the original image after successful processing and after the final failed attempt. The database record and derived information are retained, including OCR text, EXIF fields (which may include GPS coordinates), analysis output, audit events, the submitted fact-check query, and external references. The daily cleanup task is a backup for old completed or failed submissions whose files remain.

When enabled, Google Cloud Vision or SerpApi may receive the uploaded image for reverse-image matching. Google Fact Check Tools receives the claim text that the user submits, which may be edited OCR text. Review provider policies and your organization's rules before using sensitive images or claim text.

## Evaluation and checks

The repository contains a labeled-dataset evaluation utility. With the project dependencies, model checkpoint, and labeled image folder available:

```powershell
python tools/eval_pixifai.py --root <dataset-folder> --out predictions.csv
python tools/eval_pixifai.py --root <dataset-folder> --variant jpeg70 --out predictions-jpeg70.csv
```

The dataset folder should contain `labels.csv` in the format used by `tools/eval_detector.py`, or `ai/` and `real/` subfolders. The JPEG variant can help examine sensitivity to recompression. Report the dataset composition, threshold, and per-class results; do not present one accuracy number as proof of general performance.

For a Django configuration check inside the running web container:

```powershell
docker compose exec web python manage.py check
```

## Important limitations and production checklist

- Classifier and heuristic output is fallible and can misclassify real or synthetic images. C2PA can validate a signed provenance claim when a trusted manifest is present; absence of a manifest does not prove an image is authentic.
- Reverse-image similarity scores are assigned by application logic and are not calibrated probabilities. Published fact-check references are contextual sources for a searched claim, not an automatic determination that the uploaded image is false. Fact-check search requires a configured Google Fact Check Tools API key and user-submitted claim text.
- Legal mappings are static rule-based associations. They are preliminary review cues, not legal advice or a determination that a law was violated.
- The submission viewset currently uses a global submission queryset and the duplicate-hash lookup is not scoped to the requesting account. Do not use it for private multi-user submissions until object-level ownership checks are added and reviewed.
- Registration is public by default. Restrict it if accounts should be agency-only.
- The current CORS setting allows all origins by default. Before deployment, set `CORS_ALLOW_ALL_ORIGINS=False` and configure `CORS_ALLOWED_ORIGINS`.
- Configure production `SECRET_KEY`, `DEBUG=0`, `ALLOWED_HOSTS`, HTTPS/CSRF settings, database and Redis credentials, and a suitable persistent media/database policy. The Compose setup is a deployment baseline, not a security review.
- The interface restricts selection to JPEG, PNG, and WebP. Confirm and enforce upload size limits at the server or reverse proxy before accepting uploads from untrusted clients.

## Repository map

```text
accounts/                 Account, sign-in, registration, and token views
detection/                Submission API, models, analysis pipeline, Celery tasks
detection/services/       OCR, EXIF/C2PA, forensic, face, tagging, search services
legalmap/                 Legal reference models, API, seed data, mapping rules
audit/                    Analysis and user-action audit records
pixifai/                  Django settings, URLs, WSGI/ASGI, Celery app
templates/                Django-rendered dashboard and sign-in pages
model_weights/            EfficientNet, YOLO, and Teachable Machine model files
config/                   C2PA trust-anchor bundle
tools/                    Dataset preparation and classifier evaluation utilities
docker-compose.yml        Web, worker, beat, PostgreSQL, and Redis services
Dockerfile                Python runtime and system tools
requirements.txt          Python dependencies
env example               Safe template for local environment settings
```

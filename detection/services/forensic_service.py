"""
Forensic manipulation & synthetic media analysis.

Combines:
1. Error Level Analysis (ELA) for localized splicing/tampering.
2. Spectral / High-Frequency Noise Residual & Color Correlation heuristics for AI/Diffusion detection.
3. Provenance & Container Metadata inspection (PNG chunks, C2PA/AI markers, missing camera EXIF).
4. Optional EfficientNet-B0 PyTorch classifier when trained weights are present.
"""

import io
import os 
import logging
from pathlib import Path
import time
import numpy as np
from PIL import Image, ImageChops
from django.conf import settings

logger = logging.getLogger(__name__)

try:
    import torch
    import torchvision.transforms as transforms
    import torchvision.models as models

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    _has_torch = True

    transform = transforms.Compose([
        transforms.Resize((224, 224)),
        transforms.ToTensor(),
        transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
    ])
except ImportError:
    _has_torch = False
    device = None
    transform = None

# Module-level values; these are filled when the model loads.
_cnn_model = None
_cnn_metadata = None
_cnn_transform = None

def _band_from_env(default=0.10):
    raw = os.environ.get("FORENSIC_INCONCLUSIVE_BAND", "")
    try:
        value = float(raw) if raw else default
    except ValueError:
        logger.warning("Bad FORENSIC_INCONCLUSIVE_BAND=%r; using %.2f", raw, default)
        value = default
    return min(max(value, 0.0), 0.5)


# Half-width of the "inconclusive" zone around the checkpoint's threshold. 0.10 is a
# placeholder: choose it from tools/sweep_threshold.py output and set it in .env.
INCONCLUSIVE_BAND = _band_from_env()


def decide_verdict(real_probability: float, threshold: float, band: float) -> str:
    """AI below threshold-band, real at/above threshold+band, inconclusive in between."""
    if real_probability < threshold - band:
        return "manipulated"
    if real_probability >= threshold + band:
        return "authentic"
    return "inconclusive"

#bsgcasa/ai-vs-real-image-detector built on EfficientNet-B0, trained on 14k real vs AI-generated images. Sourced from Hugging Face https://huggingface.co/bsgcasa/ai-vs-real-image-detector
CNN_WEIGHTS_PATH = Path(settings.BASE_DIR) / "model_weights" / "efficientnet_b0_forensic_clean.pth"

ELA_QUALITY = 90
ANOMALY_BLOCK_SIZE = 32
ANOMALY_ZSCORE_THRESHOLD = 2.2

AI_SIGNATURE_KEYWORDS = [
    "stable diffusion",
    "midjourney",
    "dall-e",
    "dalle",
    "comfyui",
    "automatic1111",
    "novelai",
    "firefly",
    "imagen",
    "flux",
    "bing image creator",
    "c2pa",
    "trainedalgorithmicmedia",
    "ai generated",
    "gemini",
]


def get_cnn_model():
    """Loads EfficientNet-B0 only when trained forensic weights are present on disk."""
    global _cnn_model, _cnn_metadata, _cnn_transform
    if not _has_torch or not CNN_WEIGHTS_PATH.exists():
        return None

    if _cnn_model is None:
        checkpoint = torch.load(
            str(CNN_WEIGHTS_PATH),
            map_location="cpu",
            weights_only=False,
        )

        class_names = checkpoint["class_names"]
        if set(class_names) != {"ai_generated", "real"}:
            raise ValueError(f"Unexpected classifier labels: {class_names}")

        model = models.efficientnet_b0(weights=None)
        in_features = model.classifier[1].in_features
        model.classifier = torch.nn.Sequential(
            torch.nn.Dropout(0.4),
            torch.nn.Linear(in_features, len(class_names)),
        )
        model.load_state_dict(checkpoint["model_state_dict"], strict=True)
        model.to(device)
        model.eval()

        image_size = int(checkpoint["img_size"])
        _cnn_transform = transforms.Compose([
            transforms.Resize((image_size, image_size)),
            transforms.ToTensor(),
            transforms.Normalize(
                checkpoint["normalize_mean"],
                checkpoint["normalize_std"],
            ),
        ])
        _cnn_metadata = {
            "class_names": class_names,
            "threshold": float(checkpoint["threshold"]),
        }
        _cnn_model = model

    return _cnn_model


def _error_level_analysis(image_path: str) -> np.ndarray:
    with Image.open(image_path) as src:
        original = src.convert("RGB")
        buffer = io.BytesIO()
        original.save(buffer, "JPEG", quality=ELA_QUALITY)
        buffer.seek(0)
        with Image.open(buffer) as resaved_src:
            resaved = resaved_src.convert("RGB")
            diff = ImageChops.difference(original, resaved)
            return np.array(diff, dtype=np.float32)


def _find_anomaly_regions(diff_array: np.ndarray) -> list[dict]:
    h, w, _ = diff_array.shape
    intensity = diff_array.mean(axis=2)

    block_scores = []
    for y in range(0, h - ANOMALY_BLOCK_SIZE, ANOMALY_BLOCK_SIZE):
        for x in range(0, w - ANOMALY_BLOCK_SIZE, ANOMALY_BLOCK_SIZE):
            block = intensity[y : y + ANOMALY_BLOCK_SIZE, x : x + ANOMALY_BLOCK_SIZE]
            block_scores.append((x, y, float(block.mean())))

    if not block_scores:
        return []

    scores = np.array([s for _, _, s in block_scores])
    mean, std = scores.mean(), scores.std()
    if std == 0:
        return []

    anomalies = []
    for x, y, score in block_scores:
        z = (score - mean) / std
        if z > ANOMALY_ZSCORE_THRESHOLD:
            anomalies.append(
                {
                    "box": [x, y, x + ANOMALY_BLOCK_SIZE, y + ANOMALY_BLOCK_SIZE],
                    "label": "ela_anomaly",
                    "confidence": round(min(1.0, float(z) / 5.0), 3),
                }
            )
    return anomalies


def _analyze_synthetic_signals(image_path: str) -> tuple[float, list[dict]]:
    """
    Evaluates container provenance, missing camera sensor metadata, and
    high-frequency noise/spectral characteristics typical of AI synthesis.
    """
    score = 0.0
    synthetic_regions = []

    with Image.open(image_path) as img:
        fmt = (img.format or "").upper()
        width, height = img.size
        info_dump = " ".join(f"{k}:{v}" for k, v in (img.info or {}).items()).lower()
        raw_exif = img.getexif()

        # 1. Direct AI Generator Metadata / C2PA Signature Check
        for kw in AI_SIGNATURE_KEYWORDS:
            if kw in info_dump:
                score += 0.85
                break

        # 2. Camera Provenance Check (271=Make, 272=Model, 36867=DateTimeOriginal)
        has_camera_make = bool(raw_exif and (raw_exif.get(271) or raw_exif.get(272)))
        has_capture_date = bool(raw_exif and raw_exif.get(36867))

        if not has_camera_make and not has_capture_date:
            score += 0.35
            if fmt == "PNG" and max(width, height) >= 768:
                score += 0.20

        # 3. Common Diffusion Resolution & Aspect Ratio Check
        if not has_camera_make and (width % 32 == 0 or height % 32 == 0 or (width * height) >= 700000):
            score += 0.12

        # 4. High-Frequency Noise Residual & Local Variance Consistency
        rgb = np.array(img.convert("RGB"), dtype=np.float32)
        gray = rgb.mean(axis=2)

        if gray.shape[0] >= 3 and gray.shape[1] >= 3:
            laplacian = (
                -4 * gray[1:-1, 1:-1]
                + gray[:-2, 1:-1]
                + gray[2:, 1:-1]
                + gray[1:-1, :-2]
                + gray[1:-1, 2:]
            )
            hf_std = float(np.std(laplacian))
        else:
            laplacian = None
            hf_std = 0.0

        # Guard against zero-variance channels (solid-color test frames)
        if float(np.std(rgb[:, :, 0])) > 0.0 and float(np.std(rgb[:, :, 1])) > 0.0:
            rg_corr = float(np.corrcoef(rgb[:, :, 0].ravel(), rgb[:, :, 1].ravel())[0, 1])
            if np.isnan(rg_corr):
                rg_corr = 0.0
        else:
            rg_corr = 0.0

        if not has_camera_make:
            if rg_corr > 0.92 or (4.0 <= hf_std <= 28.0):
                score += 0.18

            if laplacian is not None and hf_std > 0.0:
                h, w = gray.shape
                step = ANOMALY_BLOCK_SIZE * 2
                for y in range(0, h - step, step):
                    for x in range(0, w - step, step):
                        patch_std = float(np.std(laplacian[y : y + step - 2, x : x + step - 2]))
                        if patch_std > hf_std * 1.65:
                            synthetic_regions.append({
                                "box": [x, y, x + step, y + step],
                                "label": "synthetic_frequency_artifact",
                                "confidence": round(min(0.98, patch_std / (hf_std * 2.5)), 3),
                            })

    return min(0.96, score), synthetic_regions[:24]


def analyze(image_path: str) -> dict:
    """
    Runs multi-layer forensic analysis combining ELA splicing detection,
    AI/Synthetic frequency & provenance heuristics, and optional CNN weights.
    """
    start_time = time.perf_counter()

    diff_array = _error_level_analysis(image_path)
    ela_regions = _find_anomaly_regions(diff_array)

    total_blocks = max(
        1,
        (diff_array.shape[0] // ANOMALY_BLOCK_SIZE) * (diff_array.shape[1] // ANOMALY_BLOCK_SIZE),
    )
    ela_score = round(min(1.0, len(ela_regions) / total_blocks * 4.0), 3)

    synth_score, synth_regions = _analyze_synthetic_signals(image_path)
    combined_regions = ela_regions if len(ela_regions) >= len(synth_regions) else synth_regions

    model = get_cnn_model()

    if model is not None and transform is not None:
        with Image.open(image_path) as src:
            image = src.convert("RGB")
            tensor = transform(image).unsqueeze(0).to(device)

    if model is None or _cnn_transform is None or _cnn_metadata is None:
        manipulation_score = round(max(ela_score, synth_score), 3)
        verdict = "inconclusive"
        model_name = "PixifAI Spectral + ELA Heuristic Engine"
        model_version = "v1.1"
    else:
        image = Image.open(image_path).convert("RGB")
        tensor = _cnn_transform(image).unsqueeze(0).to(device)

        with torch.inference_mode():
            logits = model(tensor)
            probabilities = torch.nn.functional.softmax(logits, dim=1)[0]

        class_names = _cnn_metadata["class_names"]
        ai_index = class_names.index("ai_generated")
        real_index = class_names.index("real")

        ai_probability = float(probabilities[ai_index])
        real_probability = float(probabilities[real_index])
        real_threshold = _cnn_metadata["threshold"]

        manipulation_score = ai_probability
        
        verdict = decide_verdict(real_probability, _cnn_metadata["threshold"], INCONCLUSIVE_BAND)
        
        model_name = "EfficientNet-B0 AI-vs-Real"
        model_version = f"candidate-1 cutoff={_cnn_metadata['threshold']:.2f} band={INCONCLUSIVE_BAND:.2f}"
        
        logger.info(
            "Classifier check: model=%s ai_probability=%.4f real_probability=%.4f real_threshold=%.4f verdict=%s",
            model_name, ai_probability, real_probability, real_threshold, verdict,
        )

    elapsed_ms = int((time.perf_counter() - start_time) * 1000)

    return {
        "model_name": model_name,
        "model_version": model_version,
        "manipulation_score": manipulation_score,
        "verdict": verdict,
        "anomaly_regions": combined_regions,
        "processing_time_ms": elapsed_ms,
    }

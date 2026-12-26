import os

os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = (
    "1"  # Transformers uses .isin for an op, which is not supported on MPS
)

from raw2md_engine.surya.detection.ppocr import PPOCRDetectionPredictor
from raw2md_engine.surya.layout.v4 import V4LayoutPredictor
from raw2md_engine.surya.recognition.xiaomi import XiaomiRecognitionPredictor
from raw2md_engine.surya.settings import settings as surya_settings
from raw2md_engine.surya.table_rec.table_transformer import TableTransformerPredictor


def create_model_dict(
    device=None,
    dtype=None,
    *,
    weights_dir: str,
) -> dict:
    surya_settings.MODEL_DIR = weights_dir
    return {
        "layout_model": V4LayoutPredictor.load(device=device, dtype=dtype),
        "recognition_model": XiaomiRecognitionPredictor.load(
            device=device, dtype=dtype
        ),
        "table_rec_model": TableTransformerPredictor.load(device=device, dtype=dtype),
        "detection_model": PPOCRDetectionPredictor.load(device=device, dtype=dtype),
    }

from pydantic import BaseModel

from raw2md_engine.surya.common.polygon import PolygonBox


class TextDetectionResult(BaseModel):
    bboxes: list[PolygonBox]
    image_bbox: list[float]

"""Text line detection with PP-OCRv6 medium.

`PPOCRDetectionPredictor` finds the text lines of page images and table crops:
one `TextDetectionResult` per image, with its boxes in image pixels. The model
reads each image in its own size, so a page and a table crop share no batch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from raw2md_engine.surya.common.polygon import PolygonBox
from raw2md_engine.surya.common.util import clean_boxes
from raw2md_engine.surya.detection.rows import join_quads
from raw2md_engine.surya.detection.schema import TextDetectionResult
from raw2md_engine.surya.detection.signs import take_signs

# The checkpoint folder under the weights folder of the engine.
CHECKPOINT = "text_detection/pp-ocrv6-medium-2026_06_12"

# An image keeps its size up to this long side. The processor config instead
# enlarges an image with a short side under 736 px.
IMAGE_LIMIT = {"limit_side_len": 4000, "limit_type": "max"}
# The values of the model authors. The defaults of the image processor belong
# to PP-OCRv5 and lose lines of a noisy scan.
POST_PROCESS = {
    "threshold": 0.2,
    "box_threshold": 0.45,
    "unclip_ratio": 1.4,
    "max_candidates": 3000,
}
# `box_threshold` already chose the boxes, so no later threshold must cut one.
CONFIDENCE = 1.0
# The post-processor gives int16 coordinates, so a longer side would wrap.
MAX_SIDE = 32767


def line_result(quads: Any, size: tuple[int, int]) -> TextDetectionResult:
    """The lines of one image from its quads, an array of shape (N, 4, 2)."""
    bounds = [0, 0, *size]
    boxes = [
        PolygonBox(polygon=quad.astype(float), confidence=CONFIDENCE) for quad in quads
    ]
    for box in boxes:
        box.fit_to_bounds(bounds)
    # A box inside another one would give its text twice.
    return TextDetectionResult(bboxes=clean_boxes(boxes), image_bbox=bounds)


class PPOCRDetectionPredictor:
    """Finds the text lines of images: one `TextDetectionResult` per image."""

    def __init__(self, model: Any, processor: Any, device: str, dtype: Any) -> None:
        self.model = model
        self.processor = processor
        self.device = device
        self.dtype = dtype
        self.disable_tqdm = False

    @classmethod
    def load(
        cls, device: str | None = None, dtype: Any = None
    ) -> PPOCRDetectionPredictor:
        import torch
        from transformers import AutoImageProcessor, AutoModelForObjectDetection

        from raw2md_engine.surya.settings import settings

        if settings.MODEL_DIR is None:
            raise RuntimeError("the folder of the engine weights is not set")
        path = Path(settings.MODEL_DIR) / CHECKPOINT
        device = device or settings.TORCH_DEVICE_MODEL
        dtype = dtype or torch.float32
        model = AutoModelForObjectDetection.from_pretrained(
            path, dtype=dtype, use_kernels=False
        )
        processor = AutoImageProcessor.from_pretrained(path)
        return cls(model.to(device).eval(), processor, device, dtype)

    def _detect(self, image: Image.Image, join_rows: bool) -> TextDetectionResult:
        import torch

        inputs = self.processor(
            images=[image.convert("RGB")], return_tensors="pt", **IMAGE_LIMIT
        )
        with torch.inference_mode():
            outputs = self.model(
                pixel_values=inputs["pixel_values"].to(self.device, self.dtype)
            )
        # OpenCV reads no float16 map.
        outputs.last_hidden_state = outputs.last_hidden_state.float()
        # Rounded up, so a thin image keeps a side of one pixel at least.
        longest = max(*image.size, MAX_SIDE)
        width, height = (-(-side * MAX_SIDE // longest) for side in image.size)
        found = self.processor.post_process_object_detection(
            outputs,
            target_sizes=torch.tensor([[height, width]]),
            **POST_PROCESS,
        )[0]
        # An image without text gives an array without the corner axes.
        quads = found["boxes"].cpu().numpy().reshape(-1, 4, 2).astype(float)
        quads *= (image.width / width, image.height / height)
        if join_rows:
            quads = take_signs(np.asarray(image.convert("L")), join_quads(quads))
        return line_result(quads, image.size)

    def __call__(
        self,
        images: list[Image.Image],
        batch_size: int | None = None,
        join_rows: bool = False,
    ) -> list[TextDetectionResult]:
        """Find the lines of each image, in order.

        `batch_size` has no effect: the images differ in size, and a batch
        raises the memory peak for almost no time. `join_rows` puts the parts of
        a row with an inline fraction into one box, and the sign to the left of
        a box into it. It is for pages only: in a table it would join the values
        of two rows and take in the grid.
        """
        import torch
        from tqdm import tqdm

        results = [
            self._detect(image, join_rows)
            for image in tqdm(
                images, desc="Detecting bboxes", disable=self.disable_tqdm
            )
        ]
        # The caching allocator keeps the blocks of every image size.
        torch.cuda.empty_cache()
        return results

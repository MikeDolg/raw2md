"""Table structure recognition with Table Transformer 1.1.

`TableTransformerPredictor` finds the boxes of the rows, the columns, the
spanning cells, and the column header in each table crop, and `build_grid`
makes the cells of the crop from them. Each `TableResult` keeps the boxes of
the model, so that a caller with the text of the crop can build the grid
again.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image

from raw2md_engine.surya.table_rec.grid import SCORE_THRESHOLD, build_grid
from raw2md_engine.surya.table_rec.schema import TableDetection, TableResult

# The checkpoint folder under the weights folder of the engine.
CHECKPOINT = "table_recognition/table-transformer-1.1-all-2023_11_18"

# The checkpoint scales the longer side of a crop to 800 px. Its processor
# config names only that edge, and transformers 5 needs both.
IMAGE_SIZE = {"shortest_edge": 800, "longest_edge": 800}

# A batch pads its crops to one size, and the model then moves its boxes by
# up to 20 px. One crop at a time reads faster on a 4 GB card as well.
DEFAULT_BATCH_SIZE = 1


def checkpoint_config(raw: dict[str, Any]) -> dict[str, Any]:
    """The model config of the checkpoint in the form that transformers 5 takes.

    transformers 5 refuses the `null` dilation of the checkpoint. The backbone
    weights come with the checkpoint, so the model downloads no backbone.
    """
    return {**raw, "dilation": False, "use_pretrained_backbone": False}


def _as_list(values: Any) -> list[Any]:
    return values.tolist() if hasattr(values, "tolist") else list(values)


def detections(
    result: dict[str, Any], id2label: dict[int, str]
) -> list[TableDetection]:
    """The boxes of one crop from the post-processing of `transformers`."""
    return [
        TableDetection(
            label=id2label[int(label)],
            score=float(score),
            bbox=[float(value) for value in box],
        )
        for label, score, box in zip(
            _as_list(result["labels"]),
            _as_list(result["scores"]),
            _as_list(result["boxes"]),
            strict=True,
        )
    ]


class TableTransformerPredictor:
    """Reads the grid of table crops: one `TableResult` per crop."""

    def __init__(self, model: Any, processor: Any, device: str, dtype: Any) -> None:
        self.model = model
        self.processor = processor
        self.device = device
        self.dtype = dtype
        self.disable_tqdm = False

    @classmethod
    def load(
        cls, device: str | None = None, dtype: Any = None
    ) -> TableTransformerPredictor:
        import torch
        from transformers import (
            AutoImageProcessor,
            TableTransformerConfig,
            TableTransformerForObjectDetection,
        )

        from raw2md_engine.surya.settings import settings

        if settings.MODEL_DIR is None:
            raise RuntimeError("the folder of the engine weights is not set")
        path = Path(settings.MODEL_DIR) / CHECKPOINT
        device = device or settings.TORCH_DEVICE_MODEL
        dtype = dtype or torch.float32
        raw = json.loads((path / "config.json").read_text(encoding="utf-8"))
        config = TableTransformerConfig.from_dict(checkpoint_config(raw))
        model = TableTransformerForObjectDetection.from_pretrained(
            path, config=config, dtype=dtype
        )
        processor = AutoImageProcessor.from_pretrained(path, size=IMAGE_SIZE)
        return cls(model.to(device).eval(), processor, device, dtype)

    def _detect(self, images: list[Image.Image]) -> list[list[TableDetection]]:
        import torch

        inputs = self.processor(images=images, return_tensors="pt")
        with torch.inference_mode():
            outputs = self.model(
                pixel_values=inputs["pixel_values"].to(self.device, self.dtype),
                pixel_mask=inputs["pixel_mask"].to(self.device),
            )
        results = self.processor.post_process_object_detection(
            outputs,
            threshold=SCORE_THRESHOLD,
            target_sizes=[(image.height, image.width) for image in images],
        )
        id2label = dict(self.model.config.id2label)
        return [detections(result, id2label) for result in results]

    def __call__(
        self, images: list[Image.Image], batch_size: int | None = None
    ) -> list[TableResult]:
        from tqdm import tqdm

        batch_size = batch_size or DEFAULT_BATCH_SIZE
        images = [
            image if image.mode == "RGB" else image.convert("RGB") for image in images
        ]
        crops: list[list[TableDetection]] = []
        for start in tqdm(
            range(0, len(images), batch_size),
            desc="Recognizing tables",
            disable=self.disable_tqdm,
        ):
            crops.extend(self._detect(images[start : start + batch_size]))
        return [
            build_grid(boxes, image.size)
            for boxes, image in zip(crops, images, strict=True)
        ]

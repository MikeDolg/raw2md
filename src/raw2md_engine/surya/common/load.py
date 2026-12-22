from typing import Any

import torch

from raw2md_engine.surya.settings import settings


class ModelLoader:
    def __init__(self, checkpoint: str | None = None):
        self.checkpoint = checkpoint

    def model(
        self,
        device: torch.device | str | None = settings.TORCH_DEVICE_MODEL,
        dtype: torch.dtype | str | None = settings.MODEL_DTYPE,
        attention_implementation: str | None = None,
    ) -> Any:
        raise NotImplementedError

    def processor(
        self,
        device: torch.device | str | None = settings.TORCH_DEVICE_MODEL,
        dtype: torch.dtype | str | None = settings.MODEL_DTYPE,
    ) -> Any:
        raise NotImplementedError

import torch


class Settings:
    # Fixed values: the engine reads no environment variable and no settings
    # file. The caller passes the device and the batch size.

    MODEL_DIR: str | None = None  # Set by marker.models.create_model_dict

    @property
    def TORCH_DEVICE_MODEL(self) -> str:
        if torch.cuda.is_available():
            return "cuda"

        if torch.backends.mps.is_available():
            return "mps"

        try:
            import torch_xla

            if len(torch_xla.devices()) > 0:
                return "xla"
        except Exception:
            pass

        return "cpu"


settings = Settings()

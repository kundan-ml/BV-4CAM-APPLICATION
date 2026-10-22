"""Legacy compatibility estimate, unchanged and never applied to DSM inference."""

from PIL import Image

from app.models.datasets import SampleRecord
from app.models.registration import RegistrationTransform


def estimate_transforms(sample: SampleRecord) -> list[RegistrationTransform]:
    transforms = []
    for channel, record in sorted(sample.images.items()):
        with Image.open(record.absolute_path) as image:
            width, _ = image.size
        seed = sum(ord(char) for char in sample.id + channel)
        transforms.append(
            RegistrationTransform(
                channel=channel,
                tx_px=round(((seed % 13) - 6) * 0.17, 3),
                ty_px=round((((seed // 7) % 13) - 6) * 0.17, 3),
                rotation_deg=round((((seed // 11) % 11) - 5) * 0.018, 4),
                scale=round(1 + (((seed // 17) % 9) - 4) * 0.0004, 6),
                um_per_pixel=round(14737 / max(width, 1), 6),
            )
        )
    return transforms

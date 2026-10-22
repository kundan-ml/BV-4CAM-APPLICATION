from PIL import Image, ImageFilter, ImageStat


def measure(image: Image.Image) -> float:
    if image.width <= 2 or image.height <= 2:
        return 0.0
    # FIND_EDGES preserves source border pixels; do not count them as sharpness.
    edges = image.filter(ImageFilter.FIND_EDGES)
    interior = edges.crop((1, 1, edges.width - 1, edges.height - 1))
    return round(float(ImageStat.Stat(interior).stddev[0]), 2)

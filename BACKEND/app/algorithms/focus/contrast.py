from PIL import Image, ImageStat


def measure(image: Image.Image) -> float:
    return round(float(ImageStat.Stat(image).stddev[0]), 2)

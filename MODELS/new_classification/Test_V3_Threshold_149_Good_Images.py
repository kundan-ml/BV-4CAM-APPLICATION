"""Epoch 149: compare default and class-specific thresholds on known Good Lens images."""
import os

# Set GPU before importing TensorFlow
os.environ["CUDA_VISIBLE_DEVICES"] = "-1"

import tensorflow as tf
import numpy as np
import time
import shutil
import re
import pandas as pd

from tqdm import tqdm
from PIL import Image


# ============================================================
# TensorFlow information
# ============================================================

print("=" * 70)
print("TensorFlow version:", tf.__version__)

print("GPU devices:", tf.config.experimental.list_physical_devices("GPU"))

print("=" * 70)


# ============================================================
# Frozen graph wrapper
# ============================================================

def wrap_frozen_graph(graph_def, inputs, outputs, print_graph=False):

    def _imports_graph_def():
        tf.compat.v1.import_graph_def(graph_def,name="")

    wrapped_import = tf.compat.v1.wrap_function(_imports_graph_def,[])

    import_graph = wrapped_import.graph

    if print_graph:

        print("-" * 70)
        print("Frozen model layers:")

        layers = [op.name for op in import_graph.get_operations()]

        for layer in layers:
            print(layer)

        print("-" * 70)

    return wrapped_import.prune(
        tf.nest.map_structure(import_graph.as_graph_element,inputs),
        tf.nest.map_structure(import_graph.as_graph_element,outputs)
    )


# ============================================================
# TIFF IMAGE LOADING
# ============================================================

def _load_tiff_image(path):

    """
    Load TIFF using PIL.

    TensorFlow 2.5 does not have native TIFF decoding,
    therefore PIL is used here.
    """

    # tf.py_function passes an EagerTensor wrapping the bytes,
    # not raw bytes directly -- unwrap it first.
    if not isinstance(path, (str, bytes)):
        path = path.numpy()

    if isinstance(path, bytes):
        path = path.decode("utf-8")

    # Open TIFF
    with Image.open(path) as source:
        img = source.convert("L")

    # Convert to grayscale
    # Model expects 1 channel
    img = img.convert("L")

    # Convert to numpy float32
    img = np.array(
        img,
        dtype=np.float32
    )

    # Add channel dimension
    # H x W
    # becomes
    # H x W x 1
    img = np.expand_dims(
        img,
        axis=-1
    )

    # Resize
    img = tf.image.resize(
        img,
        size,
        method=resize_method
    )

    # Convert Tensor -> NumPy
    img = img.numpy()

    # Normalize
    img = (
        img - img_mean
    ) / (
        img_std_dev + 1e-7
    )

    return img.astype(np.float32)


# ============================================================
# TensorFlow dataset preprocessing
# ============================================================

def resize_image(image_path, labels):

    """
    Load TIFF image, resize, normalize.

    Returns:

        image
        label
        original image path
    """

    image = tf.py_function(
        func=_load_tiff_image,
        inp=[image_path],
        Tout=tf.float32
    )

    # Tell TensorFlow the final shape
    image.set_shape(
        [
            size[0],
            size[1],
            1
        ]
    )

    return image, labels, image_path


def _long_path(path):
    """Use Windows extended-length paths for prediction image copies."""
    path = os.path.abspath(path)
    if os.name != "nt":
        return path
    prefix = "\\\\?\\"
    if path.startswith(prefix):
        return path
    if path.startswith("\\\\"):
        return prefix + "UNC\\" + path[2:]
    return prefix + path



def decide(scores, limits):
    eligible = np.flatnonzero(scores >= limits)
    if eligible.size:
        return int(eligible[np.argmax(scores[eligible])]), False
    return int(np.argmax(scores)), True

if __name__ == "__main__":
    from pathlib import Path
    from datetime import datetime
    class_label_dict = {
        'Dark Edge': 0,
        'Illumination': 1,
        'Lens Not Competly Settled in Cuvette': 2,
        'Lens Off Center In Cuvette': 3,
        'Multiple Contact Lenses': 4,
        'No Lens': 5,
        'Non Circular lens': 6,
        'Good Lens': 7,
        'Underdose PVA': 8,
        'Water On Cuvette': 9,
        'camera Issue': 10,
        'Flip Lens': 11,
    }
    list_class = list(class_label_dict)
    num_of_classes = len(list_class)
    thresholds = [0.5] * num_of_classes
    non_circular_threshold = 0.90  # experimental, tune on validation only
    thresholds[class_label_dict["Non Circular lens"]] = non_circular_threshold
    size = (576, 672)
    resize_method = "area"  # V2-compatible; use "bilinear" to match training.
    img_mean = 63.367997287092855
    img_std_dev = 79.58048885600807
    input_name = "x:0"
    output_name = "Identity:0"
    move_imgs = True
    logs = False  # tqdm progress bar is retained

    root = Path(r"C:\Users\EmageVision\Downloads\good_images\good_images")
    model_path = Path(r"D:\classification_MODEL\V3\PB_Models\Checkpoint-0148.hdf5.pb")
    results_root = Path(r"C:\Classification_Results\V3\Threshold_148_Good_Images")
    if not root.is_dir():
        raise FileNotFoundError(root)
    if not model_path.is_file() or not model_path.stat().st_size:
        raise FileNotFoundError(model_path)
    extensions = {".tif", ".tiff", ".bmp", ".png", ".jpg", ".jpeg"}
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in extensions)
    if not files:
        raise RuntimeError("No supported images found")
    results_root.mkdir(parents=True, exist_ok=True)
    required = (sum(p.stat().st_size for p in files) if move_imgs else 0) + 100*1024**2
    free = shutil.disk_usage(results_root).free
    print(f"Dataset: {root}\nModel: {model_path}\nImages: {len(files)}")
    print(f"Required: {required/1024**3:.3f} GiB; available: {free/1024**3:.3f} GiB")
    if free < required:
        raise RuntimeError("Insufficient output disk space. Free space or set move_imgs=False.")
    run_dir = results_root / datetime.now().strftime("Test_%Y%m%d_%H%M%S_%f")
    run_dir.mkdir()
    with tf.io.gfile.GFile(str(model_path), "rb") as f:
        graph_def = tf.compat.v1.GraphDef()
        graph_def.ParseFromString(f.read())
    frozen_func = wrap_frozen_graph(graph_def, [input_name], [output_name])
    if frozen_func.inputs[0].shape.as_list()[1:] != [576, 672, 1]:
        raise RuntimeError("Unexpected model input shape")
    if frozen_func.outputs[0].shape.as_list()[-1] != num_of_classes:
        raise RuntimeError("Unexpected model output class count")
    good = class_label_dict["Good Lens"]
    nc = class_label_dict["Non Circular lens"]
    baseline_limits = np.full(num_of_classes, 0.5)
    adjusted_limits = np.asarray(thresholds)
    rows = []
    before = np.zeros(num_of_classes, dtype=int)
    after = np.zeros(num_of_classes, dtype=int)
    for path in tqdm(files, desc="Processing images"):
        img = tf.constant(_load_tiff_image(str(path))[None, ...])
        scores = frozen_func(x=img)[0][0].numpy().astype(np.float32)
        if scores.shape != (num_of_classes,) or not np.all(np.isfinite(scores)):
            raise RuntimeError(f"Invalid prediction: {path}")
        old, old_fallback = decide(scores, baseline_limits)
        new, new_fallback = decide(scores, adjusted_limits)
        before[old] += 1
        after[new] += 1
        rows.append({"Image": str(path), "Actual": "Good Lens", "Baseline": list_class[old],
                     "Prediction": list_class[new], "Changed": old != new,
                     "Baseline fallback": old_fallback, "Adjusted fallback": new_fallback,
                     **{f"Score: {name}": float(scores[i]) for i, name in enumerate(list_class)}})
        if move_imgs:
            dest = run_dir / "Prediction_images" / "Good Lens" / list_class[new] / path.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(_long_path(str(path)), _long_path(str(dest)))
    pd.DataFrame(rows).to_csv(run_dir / "Prediction_Scores.csv", index=False)
    summary = pd.DataFrame({"Predicted class": list_class, "Baseline count": before, "Adjusted count": after})
    summary.to_csv(run_dir / "Prediction_Comparison.csv", index=False)
    for name, counts in [("Baseline", before), ("Adjusted", after)]:
        cm = np.zeros((num_of_classes, num_of_classes), dtype=int)
        cm[good] = counts
        pd.DataFrame(cm, index=list_class, columns=list_class).to_csv(run_dir / f"Confusion_Matrix_{name}.csv")
    print(summary.to_string(index=False))
    print(f"Good Lens recall: {100*before[good]/len(files):.2f}% -> {100*after[good]/len(files):.2f}%")
    print(f"Non Circular predictions: {before[nc]} -> {after[nc]}")
    print(f"Changed predictions: {sum(r['Changed'] for r in rows)}")
    print("False acceptance cannot be measured on Good Lens images alone.")
    print(f"Results: {run_dir}")

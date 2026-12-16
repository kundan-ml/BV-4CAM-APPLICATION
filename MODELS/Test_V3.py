r"""V3 batch frozen-PB testing, adapted from the organization V1 test code.
Run in classification_tf25: python Test.py
Input: D:\classification_MODEL\V3\ValandTest\Test (688 original images).
Models: five PB files produced by H5_Pb_Tf2_V3.py in PB_Models.
Val is never read. Source images and models are not modified.
Original inference, area resizing, 0.5 threshold with argmax fallback,
confusion matrix, precision/recall and prediction-copy functions retained.
Area resizing matches V2 testing, not training's bilinear resize.
Set resize_method = "bilinear" in MAIN for training-matched preprocessing.
Windows extended-length paths are used for prediction copies.
CPU mode is enabled. Set move_imgs=False to avoid image copies.
Each run creates a new timestamped directory with five checkpoint folders,
Confusion_Matrix.csv per model and a combined Model_Comparison.csv.
Comparison reports image-level metrics, not pair-level decisions.
Epoch 53 is the validation-selected model; selecting using Test results
would require another independent holdout for unbiased final evaluation.
"""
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
    img = Image.open(path)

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


# ============================================================
# Convert class ID -> class name
# ============================================================

def get_key(val):

    for key, value in class_label_dict.items():

        if val == value:
            return key

    return "Unknown"


# ============================================================
# Dataset / folder checking
# ============================================================

def check_dataset(root_dir):

    print()
    print("=" * 70)
    print("IMAGE DATASET CHECK")
    print("=" * 70)

    print("Root directory:")
    print(root_dir)

    if not os.path.exists(root_dir):

        raise RuntimeError(
            f"Root directory does not exist:\n{root_dir}"
        )

    print("Root directory exists: True")

    # --------------------------------------------------------
    # Find folders directly under root directory
    # --------------------------------------------------------

    folders = []

    for name in os.listdir(root_dir):

        full_path = os.path.join(
            root_dir,
            name
        )

        if os.path.isdir(full_path):

            folders.append(name)

    folders.sort()

    print()
    print("Class folders found:")

    for folder in folders:
        print("  ", folder)

    print()
    print(
        "Number of class folders found:",
        len(folders)
    )

    # --------------------------------------------------------
    # Check unknown folders
    # --------------------------------------------------------

    unknown_folders = [
        folder
        for folder in folders
        if folder not in class_label_dict
    ]

    if unknown_folders:

        print()
        print("WARNING: Unknown class folders found:")

        for folder in unknown_folders:
            print("  ", folder)

        print()
        print("Expected class names:")

        for class_name in class_label_dict:
            print("  ", class_name)

        raise RuntimeError(
            "\nThese folders are not present in "
            "class_label_dict."
        )

    # --------------------------------------------------------
    # Check missing folders
    # --------------------------------------------------------

    missing_folders = [
        class_name
        for class_name in class_label_dict
        if class_name not in folders
    ]

    if missing_folders:

        print()
        print("WARNING: Missing class folders:")

        for folder in missing_folders:
            print("  ", folder)

        raise RuntimeError(
            "\nSome class folders are missing."
        )


# ============================================================
# Extract images and run inference
# ============================================================

def extract_images(
    root_dir,
    move_img=True,
    logs=True
):

    """
    Obtain predictions for all images
    and calculate confusion matrix.

    When move_img is True, every image is copied to:

        move_dir/<TrueClass>/<PredictedClass>/<filename>

    So if you are testing images that all belong to ONE
    true class (e.g. running just "No Lens" images through
    this script), everything will be saved under:

        move_dir/No Lens/<whatever it predicted>/<filename>

    This lets you open move_dir/No Lens/ and immediately see
    which predicted-class subfolders it got split into --
    correct predictions land in move_dir/No Lens/No Lens/,
    while misclassifications land in
    move_dir/No Lens/<wrong class>/.
    """

    # --------------------------------------------------------
    # Check dataset
    # --------------------------------------------------------

    check_dataset(root_dir)

    # --------------------------------------------------------
    # Find images
    # --------------------------------------------------------

    valid_extensions = (
        ".tif",
        ".tiff",
        ".bmp",
        ".png",
        ".jpg",
        ".jpeg"
    )

    image_files = []

    for dir_path, _, files in os.walk(root_dir):

        for name in files:

            if name.lower().endswith(
                valid_extensions
            ):

                image_files.append(
                    os.path.join(
                        dir_path,
                        name
                    )
                )

    image_files.sort()

    # --------------------------------------------------------
    # Get true class names
    # --------------------------------------------------------

    list_classes = [
        os.path.basename(
            os.path.dirname(path)
        )
        for path in image_files
    ]

    # --------------------------------------------------------
    # Convert class names -> class IDs
    # --------------------------------------------------------

    image_labels = [
        class_label_dict[class_name]
        for class_name in list_classes
    ]

    # --------------------------------------------------------
    # Count images per class
    # --------------------------------------------------------

    image_count_per_class = {}

    for class_name in class_label_dict:

        image_count_per_class[class_name] = (
            list_classes.count(class_name)
        )

    print()
    print("Image count per class:")

    for class_name, count in image_count_per_class.items():

        print(
            f"  {class_name}: {count}"
        )

    total_num_images = len(image_files)

    print()
    print(
        f"Total number of images present : "
        f"{total_num_images}"
    )

    if total_num_images == 0:

        raise RuntimeError(
            "No images found in root_dir."
        )

    # --------------------------------------------------------
    # Show first 5 images
    # --------------------------------------------------------

    print()
    print("First 5 images:")

    for path in image_files[:5]:

        print("  ", path)

    # --------------------------------------------------------
    # Create TensorFlow dataset
    # --------------------------------------------------------

    dataset = tf.data.Dataset.from_tensor_slices(
        (
            image_files,
            image_labels
        )
    )

    dataset = dataset.map(
        resize_image,
        num_parallel_calls=4
    )

    dataset = dataset.batch(2)

    # --------------------------------------------------------
    # Create iterator
    # --------------------------------------------------------

    iterator = tf.compat.v1.data.make_one_shot_iterator(
        dataset
    )

    # --------------------------------------------------------
    # Confusion matrix
    #
    # Rows    = TRUE class
    # Columns = PREDICTED class
    # --------------------------------------------------------

    confusion_matrix = np.zeros(
        shape=(
            num_of_classes,
            num_of_classes
        ),
        dtype=np.int64
    )

    # --------------------------------------------------------
    # Per-folder move counts, so we can save a summary of
    # exactly how many images landed in each
    # move_dir/<TrueClass>/<PredictedClass>/ folder.
    # --------------------------------------------------------

    move_counts = {}

    img_cnt = 0
    cnt = 0

    # --------------------------------------------------------
    # Progress bar
    # --------------------------------------------------------

    with tqdm(
        total=total_num_images,
        desc="Processing Images"
    ) as pbar:

        while cnt < total_num_images:

            try:

                image, lbls, paths = (
                    iterator.get_next()
                )

            except tf.errors.OutOfRangeError:

                break

            # ------------------------------------------------
            # Process each image in batch
            # ------------------------------------------------

            for batch_index in range(
                image.shape[0]
            ):

                path = paths[
                    batch_index
                ].numpy().decode("utf-8")

                # Add batch dimension
                img = tf.expand_dims(
                    image[batch_index],
                    axis=0
                )

                # True label
                true_label = int(
                    lbls[batch_index].numpy()
                )

                # ------------------------------------------------
                # Model prediction
                # ------------------------------------------------

                frozen_graph_predictions = (
                    frozen_func(
                        x=tf.constant(img)
                    )[0]
                )

                predictions = (
                    frozen_graph_predictions[0]
                    .numpy()
                    .astype(np.float32)
                )

                # ------------------------------------------------
                # Threshold prediction
                # ------------------------------------------------

                threshold_prediction = [
                    predictions[i]
                    if predictions[i] >= thresholds[i]
                    else 0.0

                    for i in range(
                        len(predictions)
                    )
                ]

                # ------------------------------------------------
                # Find prediction
                # ------------------------------------------------

                if np.count_nonzero(
                    threshold_prediction
                ) == 0:

                    # Nothing crossed threshold.
                    # Fall back to normal argmax.
                    predicted_label = int(
                        np.argmax(predictions)
                    )

                else:

                    indices_above_threshold = [
                        i
                        for i, value in enumerate(
                            threshold_prediction
                        )
                        if value > 0
                    ]

                    predicted_label = max(
                        indices_above_threshold,
                        key=lambda index:
                        predictions[index]
                    )

                # ------------------------------------------------
                # Update confusion matrix
                # ------------------------------------------------

                confusion_matrix[
                    true_label,
                    predicted_label
                ] += 1

                img_cnt += 1

                # ------------------------------------------------
                # Optional logging
                # ------------------------------------------------

                if logs:

                    print(
                        f"\rProcessed: {img_cnt}/{total_num_images}",
                        end=""
                    )

                # ------------------------------------------------
                # Optional image movement
                # (saves under move_dir/<TrueClass>/<PredictedClass>/)
                # ------------------------------------------------

                if move_img:

                    key = move_image_based_on_prediction(
                        path,
                        predicted_label
                    )

                    move_counts[key] = move_counts.get(key, 0) + 1

            cnt += image.shape[0]

            pbar.update(
                image.shape[0]
            )

    print()

    # --------------------------------------------------------
    # Print results
    # --------------------------------------------------------

    print()
    print("=" * 70)
    print("INFERENCE COMPLETED")
    print("=" * 70)

    print_confusion_matrix_and_stats(
        confusion_matrix,
        image_count_per_class
    )

    # --------------------------------------------------------
    # Save move summary (only if images were actually moved)
    # --------------------------------------------------------

    if move_img:
        save_move_summary(move_counts)

    return confusion_matrix


# ============================================================
# Move/copy image based on prediction
# ============================================================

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


def move_image_based_on_prediction(
    path,
    predicted_label
):

    """
    Saves the image under:

        move_dir/<TrueClass>/<PredictedClass>/<filename>

    So if you're testing a batch of images that are all from
    one true class (e.g. only "No Lens" images), everything
    gets saved under move_dir/No Lens/, split into subfolders
    by what the model actually predicted for each image.

    Returns the "<TrueClass>/<PredictedClass>" key so the
    caller can keep a running count per folder.
    """

    # True class folder
    true_class_name = os.path.basename(os.path.dirname(path))

    # Predicted class
    predicted_class_name = get_key(predicted_label)

    # Destination:
    #
    # move_dir/
    #     True Class/
    #         Predicted Class/
    #

    dst_true_class = os.path.join(
        move_dir,
        true_class_name
    )

    dst_predicted_class = os.path.join(
        dst_true_class,
        predicted_class_name
    )

    # Create directories
    os.makedirs(
        _long_path(dst_predicted_class),
        exist_ok=True
    )

    # Destination filename
    destination = os.path.join(dst_predicted_class, os.path.basename(path))

    shutil.copy2(
        _long_path(path),
        _long_path(destination)
    )

    return f"{true_class_name}/{predicted_class_name}"


# ============================================================
# Save a summary of how many images landed in each
# move_dir/<TrueClass>/<PredictedClass>/ folder
# ============================================================

def save_move_summary(move_counts):

    print()
    print("=" * 70)
    print("IMAGE SAVE SUMMARY")
    print("=" * 70)

    rows = []

    for key, count in sorted(move_counts.items()):

        true_class, predicted_class = key.split("/", 1)

        rows.append(
            {
                "True Class": true_class,
                "Predicted Class": predicted_class,
                "Count": count,
                "Saved To": os.path.join(
                    move_dir,
                    true_class,
                    predicted_class
                )
            }
        )

        print(f"  {key}: {count}")

    df_summary = pd.DataFrame(rows)

    summary_path = os.path.join(
        move_dir,
        "move_summary.csv"
    )

    os.makedirs(
        move_dir,
        exist_ok=True
    )

    df_summary.to_csv(
        summary_path,
        index=False
    )

    print()
    print("Move summary saved to:")
    print(summary_path)


# ============================================================
# Confusion matrix + accuracy + precision
# ============================================================

def print_confusion_matrix_and_stats(
    confusion_matrix,
    image_count_per_class
):

    print()
    print("=" * 70)
    print("CONFUSION MATRIX")
    print("=" * 70)

    # --------------------------------------------------------
    # Create DataFrame
    # --------------------------------------------------------

    df_conf_mat = pd.DataFrame(
        confusion_matrix,
        index=list_class,
        columns=list_class
    )

    print()
    print(df_conf_mat)

    # --------------------------------------------------------
    # Calculate metrics
    # --------------------------------------------------------

    accuracy = []
    precision = []

    print()
    print("=" * 70)
    print("CLASS-WISE RESULTS")
    print("=" * 70)

    for i, class_name in enumerate(
        list_class
    ):

        # --------------------------------------------
        # Accuracy / Recall
        #
        # Correct predictions / true samples
        # --------------------------------------------

        total_true = image_count_per_class.get(
            class_name,
            0
        )

        if total_true > 0:

            acc = (
                confusion_matrix[i][i]
                /
                total_true
            )

        else:

            acc = 0.0

        # --------------------------------------------
        # Precision
        #
        # Correct predictions /
        # total predictions for class
        # --------------------------------------------

        total_predicted = np.sum(
            confusion_matrix[:, i]
        )

        if total_predicted > 0:

            prec = (
                confusion_matrix[i][i]
                /
                total_predicted
            )

        else:

            prec = 0.0

        accuracy.append(acc)
        precision.append(prec)

        print()
        print(
            f"{class_name}"
        )

        print(
            f"  True images : {total_true}"
        )

        print(
            f"  Correct     : "
            f"{confusion_matrix[i][i]}"
        )

        print(
            f"  Accuracy    : "
            f"{acc * 100:.2f}%"
        )

        print(
            f"  Precision   : "
            f"{prec * 100:.2f}%"
        )

        # --------------------------------------------
        # Misclassifications
        # --------------------------------------------

        for j, num in enumerate(
            confusion_matrix[i]
        ):

            if (
                j != i
                and num != 0
            ):

                print(
                    f"  Misclassified as "
                    f"{list_class[j]}: {num}"
                )

    # --------------------------------------------------------
    # Add metrics to dataframe
    # --------------------------------------------------------

    # Add the Precision row FIRST, while the DataFrame still
    # has exactly one column per class (9 columns == 9 values
    # in `precision`). Adding "Accuracy" as a column below
    # would otherwise make the DataFrame 10 columns wide,
    # causing a mismatch when the Precision row is added after.
    df_conf_mat.loc[
        "Precision"
    ] = precision

    df_conf_mat["Accuracy"] = accuracy + [np.nan]

    print()
    print("=" * 70)
    print("FINAL CONFUSION MATRIX + METRICS")
    print("=" * 70)

    print(df_conf_mat)

    # --------------------------------------------------------
    # Save CSV
    # --------------------------------------------------------

    os.makedirs(
        os.path.dirname(confus_csv),
        exist_ok=True
    )

    df_conf_mat.to_csv(
        confus_csv
    )

    print()
    print(
        "Confusion matrix saved to:"
    )

    print(
        confus_csv
    )


# ============================================================
# MAIN
# ============================================================


if __name__ == "__main__":
    from pathlib import Path
    from datetime import datetime
    import gc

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
    size = (576, 672)
    resize_method = "area"  # V2-compatible; use "bilinear" to match training.
    img_mean = 63.367997287092855
    img_std_dev = 79.58048885600807
    input_name = "x:0"
    output_name = "Identity:0"
    move_imgs = True
    logs = False  # tqdm progress bar is retained

    root = Path(r"D:\classification_MODEL\V3")
    root_dir = str(root / "Test_v3" / "Test")
    pb_dir = root / "PB_Models"
    epochs = [53, 103, 148, 149, 86]
    expected_counts = dict(zip(list_class, [2,32,4,24,68,50,120,130,130,54,58,16]))
    models = [pb_dir / f"Checkpoint-{epoch:04d}.hdf5.pb" for epoch in epochs]
    missing = [str(p) for p in models if not p.is_file() or p.stat().st_size == 0]
    if missing:
        raise FileNotFoundError("Missing or empty PB files:\n" + "\n".join(missing))

    # Preflight: exact class folders, flat layout and expected image counts.
    check_dataset(root_dir)
    extensions = {".tif", ".tiff", ".bmp", ".png", ".jpg", ".jpeg"}
    actual_counts = dict.fromkeys(list_class, 0)
    source_bytes = 0
    for p in Path(root_dir).rglob("*"):
        if p.is_file() and p.suffix.lower() in extensions:
            if p.parent.parent != Path(root_dir) or p.parent.name not in actual_counts:
                raise RuntimeError(f"Unexpected image location: {p}")
            actual_counts[p.parent.name] += 1
            source_bytes += p.stat().st_size
    print(f"Resize method: {resize_method}")
    print("\nTEST DATASET PREFLIGHT")
    for name in list_class:
        print(f"{name}: {actual_counts[name]} / {expected_counts[name]}")
    if actual_counts != expected_counts:
        raise RuntimeError("Test image counts differ from the verified V3 split.")
    expected_total = sum(expected_counts.values())
    results_root = root / "Testing_Results"
    results_root.mkdir(parents=True, exist_ok=True)
    if move_imgs and shutil.disk_usage(results_root).free < source_bytes * len(models) + 100 * 1024**2:
        raise RuntimeError("Insufficient free disk space for all prediction copies. Set move_imgs=False or free space.")
    batch_dir = results_root / datetime.now().strftime("Test_%Y%m%d_%H%M%S_%f")
    batch_dir.mkdir()
    comparison = []
    good = class_label_dict['Good Lens']
    for index, (epoch, model_path) in enumerate(zip(epochs, models), 1):
        checkpoint_name = f"Checkpoint-{epoch:04d}"
        run_dir = batch_dir / checkpoint_name
        run_dir.mkdir()
        confus_csv = str(run_dir / "Confusion_Matrix.csv")
        move_dir = str(run_dir / "Prediction_images")
        graph_path = str(model_path)
        print(f"\n[{index}/{len(models)}] Testing {checkpoint_name}")
        print(f"Dataset: {root_dir}\nModel: {graph_path}\nResults: {run_dir}")
        with tf.io.gfile.GFile(graph_path, "rb") as f:
            graph_def = tf.compat.v1.GraphDef()
            graph_def.ParseFromString(f.read())
        frozen_func = wrap_frozen_graph(graph_def, [input_name], [output_name])
        if frozen_func.inputs[0].shape.as_list()[1:] != [576, 672, 1]:
            raise RuntimeError(f"Unexpected model input shape: {frozen_func.inputs[0].shape}")
        if frozen_func.outputs[0].shape.as_list()[-1] != num_of_classes:
            raise RuntimeError("Model output class count does not match class mapping.")
        start = time.time()
        cm = extract_images(root_dir, move_imgs, logs)
        elapsed = time.time() - start
        total = int(cm.sum())
        if total != expected_total or not np.array_equal(cm.sum(axis=1), list(expected_counts.values())):
            raise RuntimeError("Inference counts do not match expected test counts.")
        correct = int(np.trace(cm))
        tp = np.diag(cm).astype(float)
        support = cm.sum(axis=1)
        predicted = cm.sum(axis=0)
        recall = np.divide(tp, support, out=np.zeros_like(tp), where=support != 0)
        precision = np.divide(tp, predicted, out=np.zeros_like(tp), where=predicted != 0)
        f1 = np.divide(2*precision*recall, precision+recall, out=np.zeros_like(tp), where=(precision+recall)!=0)
        pd.DataFrame({"Class": list_class, "Total": support, "Correct": tp.astype(int),
                      "Incorrect": support-tp.astype(int), "Precision (%)": precision*100,
                      "Recall (%)": recall*100, "F1 (%)": f1*100}).to_csv(run_dir / "Classwise_Metrics.csv", index=False)
        false_accept = int(cm[:, good].sum()-cm[good, good])
        false_reject = int(cm[good, :].sum()-cm[good, good])
        comparison.append({"Checkpoint": checkpoint_name, "Epoch": epoch,
                           "Validation-selected": epoch == 53, "Test images": total,
                           "Correct": correct, "Incorrect": total-correct,
                           "Accuracy (%)": 100*correct/total,
                           "Macro recall (%)": 100*recall.mean(), "Macro precision (%)": 100*precision.mean(),
                           "Macro F1 (%)": 100*f1.mean(), "Non-Good predicted Good": false_accept,
                           "Good predicted Non-Good": false_reject,
                           "False acceptance (%)": 100*false_accept/(total-support[good]),
                           "False rejection (%)": 100*false_reject/support[good],
                           "Inference and reporting seconds": round(elapsed, 2)})
        # Persist after every successful model; a failed later model leaves earlier results intact.
        pd.DataFrame(comparison).to_csv(batch_dir / "Model_Comparison.csv", index=False)
        print(f"Completed {checkpoint_name}: {correct}/{total} ({100*correct/total:.2f}%)")
        del frozen_func, graph_def
        tf.keras.backend.clear_session()
        gc.collect()
    print("\nALL FIVE MODELS COMPLETED")
    print(pd.DataFrame(comparison).to_string(index=False))
    print(f"Comparison saved to: {batch_dir / 'Model_Comparison.csv'}")

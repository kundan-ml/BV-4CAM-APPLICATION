"""Private line-oriented worker; run with the chosen Torch/Ultralytics Python."""

from __future__ import annotations

import json
import logging
import sys
from contextlib import redirect_stdout


def main():
    logging.basicConfig(level=logging.INFO)
    protocol = sys.stdout
    with redirect_stdout(sys.stderr):
        model_type = sys.argv[1] if len(sys.argv) > 1 else "detection"
        if model_type == "classification":
            from app.engines.classification import ClassificationEngine
            from app.engines.classification_config import (
                load_classification_config as load_config,
            )

            engine = ClassificationEngine()
        else:
            from app.engines.ml_config import load_ml_config
            from app.engines.yolov8 import YoloV8Engine

            engine = YoloV8Engine()

            def load_config():
                return load_ml_config(
                    "tiled" if model_type == "detection-tiled" else "standard"
                )

    for line in sys.stdin:
        try:
            request = json.loads(line)
            with redirect_stdout(sys.stderr):
                config = load_config()
                if request.get("prepare") is True and model_type != "classification":
                    engine.prepare_local(config)
                    result = {"prepared": True}
                else:
                    if request.get("available_only") is True:
                        from app.engines.available_channels import (
                            available_configuration,
                        )

                        config = available_configuration(config, request["images"])
                    result = engine.inspect_local(request["images"], config)
            response = {"result": result}
        except Exception as error:
            response = {"error": f"{type(error).__name__}: {error}"}
        protocol.write(
            "BV4CAM_ML_RESULT " + json.dumps(response, allow_nan=False) + "\n"
        )
        protocol.flush()


if __name__ == "__main__":
    main()

"""Explicit partial-camera ML tests; never substitute an absent illumination."""


def available_configuration(config, images):
    validate_pair = getattr(config, "validate_required_pair", None)
    if validate_pair is not None:
        validate_pair(images)
    unknown = set(images).difference({"h", "d", "n", "p"})
    if unknown:
        raise ValueError(
            "Unknown illumination channel(s): " + ", ".join(sorted(unknown))
        )
    channels = [channel for channel in config.channels if channel in images]
    if not channels:
        raise ValueError(
            "No available camera matches the model's configured illuminations. "
            "Select a model trained for this camera in Settings > Inspection model > Configure model."
        )
    # A camera may not be silently ignored because its model was trained on a
    # different modality. A single n input must never be renamed to h.
    if set(channels) != set(images):
        raise ValueError(
            "Available camera illumination is not enabled for the selected model"
        )
    return config.model_copy(update={"channels": channels})

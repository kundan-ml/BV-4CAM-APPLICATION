"""Explicit commissioning presets. Never applied to a workstation automatically."""

from app.models.hardware import HardwareConfig

# Serial identity and wiring supplied by the station owner. Addresses are
# reference information only: this application does not reconfigure the NICs.
FOUR_CAMERA_WIRING = (
    (1, "25510735", "n", "Diffuse Bright Field", "192.168.11.2"),
    (2, "25502117", "h", "Telecentric", "192.168.12.2"),
    (3, "25634402", "p", "Phase Contrast", "192.168.13.2"),
    (4, "25502118", "d", "Dark Field", "192.168.14.2"),
)


def commissioning_profiles() -> list[dict]:
    config = HardwareConfig(
        cameras=[
            {
                "id": f"camera-{number}",
                "name": f"Camera {number}",
                "serial": serial,
                "channel": channel,
                "head": 1,
            }
            for number, serial, channel, _, _ in FOUR_CAMERA_WIRING
        ]
    )
    return [
        {
            "id": "bv4cam-head-1",
            "name": "4-camera setup · Head 1",
            "cameras": config.model_dump()["cameras"],
            "network_reference": [
                {"serial": serial, "channel": channel, "illumination": name, "ip": ip}
                for _, serial, channel, name, ip in FOUR_CAMERA_WIRING
            ],
        }
    ]

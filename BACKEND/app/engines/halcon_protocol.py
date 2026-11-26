"""Bounded HALCON IPC definitions; safe to import before application settings."""

MAX_MESSAGE = 8 * 1024 * 1024
MAX_REQUEST = 32768
STARTUP_STAGES = frozenset(
    {
        "worker-started",
        "importing-runtime-config",
        "configuring-runtime",
        "importing-native-adapter",
        "initializing-native-bridge",
        "loading-halcon-core",
        "loading-halcon-cpp",
        "loading-hdevengine-cpp",
        "loading-native-library",
        "checking-native-exports",
        "checking-halcon-runtime",
        "native-health-ready",
        "reading-native-version",
    }
)

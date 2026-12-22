"""Filesystem and runtime adapters used by Whisper."""

from .media_files import (
    SUPPORTED_MEDIA_EXTENSIONS,
    MediaDiscoveryError,
    discover_media_files,
    is_supported_media_file,
)
from ..domain.execution import HardwareInfo
from .environment_check import REQUIRED_MODULES, check_environment
from .output_store import (
    OutputPlan,
    atomic_write_text,
    build_output_plan,
    copy_utf8_text,
    prepare_forced_output_directory,
    prepare_output_plan,
    write_desktop_outputs,
    write_primary_outputs,
)
from ..paths import ModelLocation
from .engines import hardware_detector, load_engine

__all__ = [
    "SUPPORTED_MEDIA_EXTENSIONS",
    "MediaDiscoveryError",
    "hardware_detector",
    "HardwareInfo",
    "REQUIRED_MODULES",
    "OutputPlan",
    "load_engine",
    "ModelLocation",
    "atomic_write_text",
    "build_output_plan",
    "check_environment",
    "copy_utf8_text",
    "discover_media_files",
    "is_supported_media_file",
    "prepare_forced_output_directory",
    "prepare_output_plan",
    "write_desktop_outputs",
    "write_primary_outputs",
]

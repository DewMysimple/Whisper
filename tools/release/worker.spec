# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import os

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata


PROJECT_ROOT = Path(SPEC).resolve().parents[2]
RELEASE_TOOLS = PROJECT_ROOT / "tools" / "release"
SOURCE_ROOT = PROJECT_ROOT / "src"

datas = collect_data_files("whisper_subtitle")
# Offline phonetic candidate search needs the bundled reading dictionaries.
datas += collect_data_files("pypinyin", includes=["*.json"])
# jsonschema imports the RFC 3987 grammar when the build environment
# includes its optional format validators (via the SBOM tooling).
datas += collect_data_files("rfc3987_syntax", includes=["*.lark"])
worker_build_stamp = os.environ.get("WHISPER_SUBTITLE_WORKER_BUILD_STAMP")
if worker_build_stamp:
    datas.append((worker_build_stamp, "whisper_subtitle/worker"))
binaries = []
# pynvml is imported dynamically by the performance sampler. PyInstaller cannot
# discover that import from static analysis, so the frozen Worker must declare it.
hiddenimports = ["pynvml"]
# Silero needs the inference runtime. Its PyInstaller hook collects provider
# DLLs without bundling the offline model converters and benchmark scripts.
hiddenimports += ["onnxruntime"]
hiddenimports += ["anyio._backends._asyncio"]
excludes = ["tkinter", "pytest", "torchvision", "torchaudio", "librosa", "numba", "scipy", "sklearn",
            "transformers.models.whisper", "onnxruntime.transformers"]
for package in ("transformers.models.qwen3_asr", "transformers.models.qwen3"):
    hiddenimports += collect_submodules(package)
hiddenimports += ["torch", "transformers", "safetensors.torch", "silero_vad.sequence_vad", "silero_vad.data"]
# Transformers inspects source files to construct lazy import maps.
datas += collect_data_files("transformers", include_py_files=True, excludes=["models/whisper"])
datas += collect_data_files("silero_vad", includes=["data/silero_vad_16k_sequence.onnx"])
for distribution in ("torch", "transformers", "safetensors", "regex", "tqdm", "packaging", "pyyaml",
                     "silero-vad", "onnxruntime", "numpy", "av", "pypinyin"):
    datas += copy_metadata(distribution)

for distribution in (
    "mcp",
    "whisper_subtitle",
    "tokenizers",
    "huggingface-hub",
    "nvidia-ml-py",
    "opencc",
):
    try:
        datas += copy_metadata(distribution)
    except Exception:
        pass

for package in (
    "av",
    "tokenizers",
    "opencc",
):
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

a = Analysis(
    [str(RELEASE_TOOLS / "worker_entry.py")],
    pathex=[str(SOURCE_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="whisper-worker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(RELEASE_TOOLS / "windows_version_info.txt"),
)
# COLLECT owns the Worker's one runtime tree. Assembly moves the console
# bootloader to the portable root, so give it the corresponding relative path.
cli = EXE(
    pyz, a.scripts, [("pyi-contents-directory _internal/worker/_internal", "", "OPTION")],
    contents_directory=".", exclude_binaries=True, name="Whisper-CLI",
    console=True, upx=False, version=str(RELEASE_TOOLS / "windows_version_info.txt"),
)
coll = COLLECT(
    exe,
    cli,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="whisper-worker",
)

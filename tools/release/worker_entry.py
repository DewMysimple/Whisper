"""Shared frozen bootstrap for the desktop Worker and portable CLI."""

import os
import sys
from pathlib import Path


if __name__ == "__main__":
    if sys.argv[1:] == ["--media-probe"]:
        from whisper_subtitle.infrastructure.media_probe import main
    elif Path(sys.executable).name.lower() == "whispersubtitle-cli.exe":
        os.environ["WHISPER_SUBTITLE_MODEL_DIR"] = str(Path(sys.executable).parent / "_internal" / "models")
        from whisper_subtitle.cli import main
    else:
        from whisper_subtitle.worker.stdio import main
    raise SystemExit(main())

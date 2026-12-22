"""Explicit opt-in console transport for automation batches."""

import json
import sys
from pathlib import Path

from ..presentation.console import progress_event_payload
from .batch import Batch, Session
from .planning import Request


def options(args, *, subtitle_options=None):
    if getattr(args, "desktop", False):
        raise ValueError("--desktop 与自动化选项不能同时使用")
    if args.skip_existing and args.on_conflict not in (None, "skip"):
        raise ValueError("--skip-existing 仅兼容 --on-conflict skip")
    if args.preserve_tree and not args.output:
        raise ValueError("--preserve-tree 需要 --output")
    return Request(
        (Path(args.input).absolute(),), Path(args.output or ".").absolute(),
        tuple(s.strip() for s in (args.format if args.format is not None else "txt").split(",")),
        args.preserve_tree, "skip" if args.skip_existing else args.on_conflict or "fail",
        args.model, args.preset, subtitle_options=subtitle_options,
        recognition_profile=args.recognition_profile,
    )


def run(args, request):
    batch = Batch(request, cache_subtitles="srt" in request.formats and not args.dry_run)
    session = Session()

    def progress(event):
        line = (json.dumps(progress_event_payload(event), ensure_ascii=False)
                if args.progress == "jsonl" else event.message)
        print(line, file=sys.stderr if args.report else sys.stdout, flush=True)

    try:
        session.run(batch, dry=args.dry_run, resume=args.resume, progress=progress)
        stream = sys.stderr if args.progress == "jsonl" and not args.report else sys.stdout
        print(json.dumps(batch.results(), ensure_ascii=False), file=stream, flush=True)
        return {"cancelled": 130, "failed": 1}.get(batch.status, 0)
    finally:
        session.close()

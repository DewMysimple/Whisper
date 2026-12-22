"""Unified command-line interface for Whisper."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import logger
from .domain.presets import (
    CLI_ALIASES,
    DEFAULT_CLI_ALIAS,
    get_preset_by_cli_alias,
)
from .paths import MODEL_DIR_ENV
from .domain.models import DEFAULT_MODEL_ID, SUPPORTED_MODEL_IDS
from .domain.parameters import DEFAULT_RECOGNITION_PROFILE, RECOGNITION_PROFILES
from .domain.subtitle_styles import SUBTITLE_STYLE_IDS, subtitle_style


def _configure_cli_encoding():
    """Prevent Windows GBK consoles from failing on Unicode log symbols."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError) as exc:
                logger.warning(
                    "无法配置 CLI 标准流编码（%s）: %s",
                    type(exc).__name__, exc,
                )


def _build_parser():
    parser = argparse.ArgumentParser(prog="whisper")
    subparsers = parser.add_subparsers(dest="command")

    transcribe = subparsers.add_parser(
        "transcribe", help="转录媒体文件或文件夹",
        description="旧模式可能覆盖同名文件并保留源旁副本。指定 --format 等自动化选项后默认拒绝冲突。",
        epilog="示例: transcribe 课程 -o 结果 --format md,srt --preserve-tree --preset cn2 --dry-run",
    )
    _batch_options(transcribe)
    _subtitle_options(transcribe, "--subtitle-style")
    reflow = subparsers.add_parser(
        "reflow", help="复用原 SRT 的逐词缓存，另存新字幕",
        description="读取原字幕和本机的逐词缓存。无需源媒体或模型，已有文件不会被覆盖。",
    )
    reflow.add_argument("source", type=Path, help="未移动、未编辑的原 SRT 文件")
    reflow.add_argument("-o", "--output", type=Path, help="新 SRT 路径，省略时在原目录自动命名")
    _subtitle_options(reflow, "--style")
    subparsers.add_parser("clear-subtitle-cache", help="清理当前用户的字幕重排缓存，保留已导出的字幕")
    watch = subparsers.add_parser("watch", help="前台监听目录，等待媒体稳定后增量处理")
    _batch_options(watch)
    watch.add_argument("--stable-seconds", type=float, default=10, help="大小和修改时间稳定秒数")
    watch.add_argument("--interval", type=float, default=2, help="轮询秒数")
    mcp = subparsers.add_parser("mcp", help="启动本地 stdio MCP 服务")
    mcp.add_argument("--input-root", required=True, help="允许读取的本地媒体目录")
    mcp.add_argument("--output-root", required=True, help="允许写入的本地输出目录")
    mcp.add_argument("--allow-text", action="store_true", help="允许经同意后分段读取已验证的转录结果")
    mcp.add_argument("--timeout", type=float, default=86400, help="每个任务执行超时秒数")
    transcribe.add_argument("--dry-run", action="store_true", help="只读预演，不加载模型")
    transcribe.add_argument("--desktop", action="store_true", help="仅旧模式，另存桌面")
    transcribe.add_argument("--report", choices=["json-v1"], help="将版本化清单写至 stdout，进度转 stderr")

    subparsers.add_parser("check", help="运行环境自检")
    worker = subparsers.add_parser("worker", help="启动无界面的常驻推理 Worker")
    worker.add_argument("--model-idle-timeout", type=float, default=900, metavar="SECONDS",
                        help="模型空闲释放秒数（默认: 900）")
    return parser


def _subtitle_json(text):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("字幕参数重复")
        return dict(pairs)

    try:
        custom = json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise argparse.ArgumentTypeError("字幕参数必须是键名唯一的 JSON 对象") from exc
    if not isinstance(custom, dict):
        raise argparse.ArgumentTypeError("字幕参数必须是 JSON 对象")
    return custom


def _subtitle_options(parser, flag):
    parser.add_argument(flag, dest="subtitle_style", choices=SUBTITLE_STYLE_IDS,
                        help="SRT 风格，转录时须在 --format 中包含 srt" if flag == "--subtitle-style"
                        else "重排风格，默认 standard")
    parser.add_argument("--subtitle-options", type=_subtitle_json, metavar="JSON",
                        help="自定义字幕参数对象，省略风格时自动选 custom")


def _resolve_style(args, language):
    style = args.subtitle_style or ("custom" if args.subtitle_options is not None else "standard")
    return subtitle_style(style, language, args.subtitle_options)


def _batch_options(transcribe):
    transcribe.add_argument("input", help="输入媒体文件或文件夹路径")
    transcribe.add_argument("-o", "--output", help="输出目录（自动化默认当前目录）")
    transcribe.add_argument("--format", help="自动化输出 txt,md,srt 任意组合，默认 txt")
    transcribe.add_argument("--preserve-tree", action="store_true", help="在指定输出根重建相对目录")
    transcribe.add_argument("--skip-existing", action="store_true", help="跳过有效格式，只补缺项")
    transcribe.add_argument("--on-conflict", choices=("fail", "skip", "auto_rename", "overwrite"),
                            help="默认 fail，overwrite 仅覆盖已规划的磁盘旧文件")
    transcribe.add_argument("--resume", action="store_true", help="恢复相同配置最近一次批次")
    transcribe.add_argument(
        "--preset",
        choices=CLI_ALIASES,
        default=DEFAULT_CLI_ALIAS,
        help="转录预设（默认: en）",
    )
    transcribe.add_argument(
        "--progress",
        choices=("text", "jsonl"),
        default="text",
        help="进度输出格式（默认: text）",
    )
    transcribe.add_argument(
        "--model-dir",
        help="本地模型目录或 Hugging Face 缓存根目录",
    )
    transcribe.add_argument("--model", choices=SUPPORTED_MODEL_IDS, default=DEFAULT_MODEL_ID,
                            help=f"本地识别模型（默认: {DEFAULT_MODEL_ID}）")
    transcribe.add_argument(
        "--recognition-profile", choices=RECOGNITION_PROFILES, default=DEFAULT_RECOGNITION_PROFILE,
        help="识别策略，默认 standard（标准），可选 smart（智能场景）或 precision（极致精度）。局部复听需要 SRT 词时间。",
    )


def _run_transcribe(args):
    from .domain.contracts import TranscriptionRequest
    from .presentation.console import run_transcription_request

    preset = get_preset_by_cli_alias(args.preset)
    request = TranscriptionRequest(
        input_path=Path(args.input),
        preset_id=preset.id,
        output_dir=None if args.output in (None, ".") else Path(args.output),
        desktop=args.desktop,
        recognition_profile=args.recognition_profile,
    )
    previous_model_dir = os.environ.get(MODEL_DIR_ENV)
    if args.model_dir:
        os.environ[MODEL_DIR_ENV] = args.model_dir
    try:
        styled = args.subtitle_style is not None or args.subtitle_options is not None
        if (args.format is not None or args.dry_run or args.preserve_tree or args.skip_existing
                or args.resume or args.on_conflict or args.report or styled):
            from .automation.console import options, run
            try:
                layout = _resolve_style(args, preset.format_language) if styled else None
                automation_request = options(args, subtitle_options=layout)
            except (ValueError, OSError) as exc:
                _build_parser().error(str(exc))
            return run(args, automation_request)
        return run_transcription_request(request, progress_format=args.progress, model_id=args.model)
    finally:
        if args.model_dir:
            if previous_model_dir is None:
                os.environ.pop(MODEL_DIR_ENV, None)
            else:
                os.environ[MODEL_DIR_ENV] = previous_model_dir


def _run_subtitle_command(args, parser):
    from .infrastructure.transcript_cache import clear_transcript_cache, load_transcript

    try:
        if args.command == "clear-subtitle-cache":
            print(f"已清理 {clear_transcript_cache()} 条字幕缓存")
            return 0
        from .application import reflow
        from .automation.planning import local

        source = local(args.source.absolute())
        language = load_transcript(source).format_language
        try:
            layout = _resolve_style(args, language)
        except ValueError as exc:
            parser.error(str(exc))
        if args.output is None:
            target = reflow.export_sibling_srt(source, layout)
        else:
            target = reflow.export_cached_srt(source, local(args.output.absolute()), layout)
        print(target)
        return 0
    except (ValueError, OSError) as exc:
        print(f"字幕操作失败：{exc}", file=sys.stderr)
        return 1


def _run_check():
    from .infrastructure.environment_check import main as check_main

    try:
        return int(check_main() or 0)
    except SystemExit as exc:
        return int(exc.code or 0)


def _run_worker(args):
    from .worker.stdio import main as worker_main

    if args.model_idle_timeout < 0:
        raise SystemExit("--model-idle-timeout must be non-negative")
    return worker_main(idle_timeout_seconds=args.model_idle_timeout)


def main(argv=None):
    _configure_cli_encoding()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "transcribe":
        return _run_transcribe(args)
    if args.command in ("reflow", "clear-subtitle-cache"):
        return _run_subtitle_command(args, parser)
    if args.command in ("watch", "mcp"):
        try:
            if args.command == "mcp":
                from .automation.server import serve
                return serve(args)
            from .automation.watch import watch
            return watch(args)
        except ValueError as exc:
            parser.error(str(exc))
    if args.command == "check":
        return _run_check()
    if args.command == "worker":
        return _run_worker(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())

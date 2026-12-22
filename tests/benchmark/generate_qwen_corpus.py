"""Generate offline synthetic stress cases for run_quality_benchmark.

Run on Windows with Microsoft Huihui Desktop and Zira Desktop installed:
python -m tests.benchmark.generate_qwen_corpus --output-dir NEW_DIRECTORY

Text comes from the scripts below and the repository fixtures, never from ASR.
Spans are measured PCM insertion boundaries, not human word annotations. Reuse
the hashed WAVs for comparisons across Windows versions or voice updates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import wave

import numpy as np


RATE = 22050
TEMPLATE = Path(__file__).with_name("quality_corpus.json")
VOICES = {"zh": "Microsoft Huihui Desktop", "en": "Microsoft Zira Desktop"}
SEED = 20261222

NARRATION = (
    "天亮以后，第一班渡轮驶入码头。",
    "船上的人推开窗户，看见远处的灯塔。",
    "沿着河岸往北走，就能找到那家旧书店。",
    "店主把昨天收到的地图铺在桌上。",
    "我们用铅笔标出了明天的路线。",
)
MIXED = (
    ("今天我们用", "Python", "写一个音频处理工具。"),
    ("先打开", "Visual Studio Code", "然后创建新的项目。"),
    ("把配置保存为", "JSON", "再提交到", "GitHub", "上。"),
    ("最后用", "Docker", "启动服务并检查日志。"),
)
FAST = (
    "采样率、量化精度、声道布局、动态范围。",
    "频谱分析、傅里叶变换、梅尔滤波、特征提取。",
    "批量推理、注意力机制、上下文窗口、显存占用。",
    "时间戳、强制对齐、语音活动检测、静音阈值。",
    "异步队列、任务调度、并发控制、缓存复用。",
)
REPETITION = (
    "请大家仔细听下面这句话。",
    "重要的事情说三遍。",
    "保存好原始文件。",
    "保存好原始文件。",
    "保存好原始文件。",
    "对，对，对，这样就可以了。",
)
LONG = (
    "这节课我们一起制作一段有声导览。",
    "首先要弄清楚听众最想了解什么。",
    "如果是第一次来到这里的游客，可以先介绍周围的环境。",
    "熟悉街区的居民可能更关心建筑背后的故事。",
    "我们从市中心的钟楼开始，沿着石板路一直向东。",
    "红砖墙上的圆形标记，是过去测量水位留下的痕迹。",
    "站在桥上向左看，能看到一排高大的梧桐树。",
    "每年秋天，落叶会把这条小路染成金色。",
    "拐角处有一座老车站，现在已经改成了图书馆。",
    "车站外面的报亭保留着当年的木制窗框。",
    "馆内的第一间展厅收藏了许多老照片。",
    "仔细观察照片右下角，可以找到当年的拍摄日期。",
    "接下来我们要记录沿途的声音，作为讲解的背景。",
    "录音前请先检查电池电量和存储卡的剩余空间。",
    "把麦克风放在离嘴巴一拳左右的位置。",
    "如果风声太大，可以移到建筑物的背面。",
    "走到河边时，请给流水声留出几秒钟的时间。",
    "经过菜市场的时候，可以记录摊主和顾客之间的问候。",
    "采访之前要征得对方同意，并说明录音的用途。",
    "每次结束后都要检查文件是否完整保存。",
    "回到工作室，我们先按照地点整理素材。",
    "打开剪辑软件，在时间轴上标出每一段的起点。",
    "把重复介绍的部分剪掉，保留必要的停顿。",
    "背景声音可以轻一些，避免盖住关键的讲解内容。",
    "使用耳机检查左右两个声道的音量是否平衡。",
    "接着请一名没有走过这条路线的朋友试听。",
    "听到不明白的地方，请他记下对应的时间。",
    "根据反馈调整语速，在重要的转弯处补充提示。",
    "完成修改后，再导出一个方便携带的版本。",
    "最后别忘了把原始录音和文字稿分别备份。",
)
BOUNDARY = "现在请认真核对字幕时间轴上的每一个标记。"


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as audio:
        if audio.getparams()[:3] != (1, 2, RATE):
            raise ValueError(f"Expected mono PCM16 at {RATE} Hz: {path}")
        return np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(float)


def _synthesize(requests: list[tuple[str, str, int]]) -> dict[str, np.ndarray]:
    """Keep SAPI out of the runtime and pass all text as data, never as shell input."""
    script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(22050,
  [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
  [System.Speech.AudioFormat.AudioChannel]::Mono)
$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
try {
  foreach ($item in (Get-Content -LiteralPath requests.json -Encoding UTF8 -Raw | ConvertFrom-Json)) {
    $voice.SelectVoice($item.voice)
    if ($voice.Voice.Name -ne $item.voice) { throw 'Required SAPI voice missing' }
    $voice.Rate = $item.rate
    $voice.SetOutputToWaveFile((Join-Path $PWD $item.file),$format)
    $voice.Speak($item.text)
    $voice.SetOutputToNull()
  }
} finally { $voice.Dispose() }
"""
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        jobs = [{"text": text, "voice": VOICES[language], "rate": rate, "file": f"{i}.wav"}
                for i, (text, language, rate) in enumerate(requests)]
        (root / "requests.json").write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       check=True, cwd=root, timeout=180)
        return {job["text"]: _read(root / job["file"]) for job in jobs}


def _bounds(pcm: np.ndarray) -> tuple[int, int]:
    # Support of the clean signal above -54 dBFS, before any backing track.
    indices = np.flatnonzero(np.abs(pcm) >= 66)
    if not indices.size:
        raise ValueError("Empty reference speech")
    return int(indices[0]), int(indices[-1]) + 1


def _speech(pcm: np.ndarray) -> np.ndarray:
    start, end = _bounds(pcm)
    trimmed = pcm[start:end]
    return trimmed * (18000 / np.max(np.abs(trimmed)))


def _sequence(lines, clips, *, gap=.26, lead=.4):
    blocks = [np.zeros(round(lead * RATE))]
    spans = []
    offset = blocks[0].size
    for line in lines:
        parts = (line,) if isinstance(line, str) else line
        for part in parts:
            clip = clips[part]
            blocks.extend((clip, np.zeros(round(.04 * RATE))))
        end = offset + sum(clips[p].size for p in parts) + (len(parts)-1) * round(.04 * RATE)
        spans.append({"text": " ".join(parts), "start": offset / RATE, "end": end / RATE})
        blocks[-1] = np.zeros(round(gap * RATE))
        offset = end + blocks[-1].size
    return np.concatenate(blocks), spans


def _music(frames: int, rate: int = RATE) -> np.ndarray:
    # Original instrumental pattern with a decaying plucked lead and bass.
    beat = rate // 2
    t = np.arange(beat) / rate
    notes = []
    for i, midi in enumerate((60, 64, 67, 72, 71, 67, 62, 65, 69, 72, 76, 74, 65, 69, 72, 67)):
        phase = 2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * t
        bass = 2 * np.pi * (130.81, 98., 110., 87.31)[i // 4] * t
        notes.append((np.sin(phase) + .28*np.sin(2*phase) + .55*np.sin(bass))
                     * np.sin(2*np.pi*t) ** 2 * np.exp(-3*t))
    return np.resize(np.concatenate(notes), frames)


def _mix(speech: np.ndarray, backing: np.ndarray, snr_db: float) -> np.ndarray:
    gain = np.linalg.norm(speech) / np.linalg.norm(backing) * 10 ** (-snr_db/20)
    mixed = speech + backing * gain
    return mixed * (26000 / np.max(np.abs(mixed)))


def generate_corpus(output_dir: Path) -> Path:
    """Create an immutable, self-contained corpus in a new directory."""
    if output_dir.exists():
        raise FileExistsError(output_dir)
    templates = json.loads(TEMPLATE.read_text(encoding="utf-8"))["samples"]
    catalog = {sample["id"]: sample for sample in templates}
    requests = [(text, "zh", 0) for text in (*NARRATION, *LONG, BOUNDARY, *REPETITION)]
    requests.extend((part, "en" if part.isascii() else "zh", 0) for line in MIXED for part in line)
    requests.extend((text, "zh", 5) for text in FAST)
    unique = list(dict.fromkeys(requests))
    clips = {key: _speech(pcm) for key, pcm in _synthesize(unique).items()}
    output_dir.mkdir(parents=True)
    samples = []

    def save(name, pcm, spans, terms=(), *, category=None, source="synthetic-sapi", **metadata):
        template = catalog.get(name, {})
        path = output_dir / f"{name}.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            audio.writeframes(np.rint(pcm).astype("<i2").tobytes())
        samples.append({
            "id": name, "category": category or template["category"],
            "preset_id": template.get("preset_id", "cn2"), "path": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "duration_seconds": pcm.size / RATE, "source_kind": source,
            "reference_text": "".join(s["text"] for s in spans),
            "reference_spans": spans, "reference_terms": list(terms), **metadata,
        })

    for name, terms in (("mandarin", ("中文语音转录",)), ("english", ("quick brown fox",))):
        template = catalog[name]
        pcm = _read(TEMPLATE.parent / template["path"])
        start, end = _bounds(pcm)
        spans = [{"text": template["reference_text"], "start": start/RATE, "end": end/RATE}]
        save(name, pcm, spans, terms, source="fixture-sapi" if name == "mandarin" else "fixture")
    narration, spans = _sequence(NARRATION, clips)
    for kind, background, snr in (
        ("music", _music(narration.size), 8),
        ("noise", np.random.default_rng(SEED).standard_normal(narration.size), 12),
    ):
        save(f"narration-{kind}", _mix(narration, background, snr), spans, ("渡轮", "灯塔", "旧书店"),
             category=f"mandarin-with-{kind}", snr_db=snr)
    save("music", _music(22*RATE)*15000, [], source="synthetic-instrumental")
    save("silence", np.zeros(catalog["silence"]["generate_silence_seconds"]*RATE), [],
         source="synthetic-silence")
    save("code-switch", *_sequence(MIXED, clips), ("Python", "Visual Studio Code", "JSON", "GitHub", "Docker"))
    save("fast-technical", *_sequence(FAST, clips, gap=.08), ("傅里叶变换", "梅尔滤波", "语音活动检测"),
         sapi_rate=5)
    long_pcm, spans = _sequence(LONG, clips, gap=.16)
    save("long-media", long_pcm, spans, ("梧桐树", "存储卡", "时间轴"))
    # Position a complete sentence across the 30-second cut without time stretching.
    head = 30*RATE - clips[BOUNDARY].size//2
    prefix = [span["text"] for span in spans if span["end"] < head/RATE - .2]
    before, prior = _sequence(prefix, clips, gap=.16)
    after, later = _sequence((BOUNDARY, LONG[-1]), clips, lead=0)
    for span in later:
        span["start"] += head / RATE
        span["end"] += head / RATE
    save("window-boundary", np.concatenate((np.pad(before, (0, head-before.size)), after)),
         prior + later, ("字幕时间轴",), category="window-boundary", boundary_seconds=30)
    save("intentional-repetition", *_sequence(REPETITION, clips, gap=.18), ("保存好原始文件",),
         category="intentional-repetition")

    manifest = output_dir / "quality_corpus.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "corpus_kind": "synthetic-stress-and-fixed-fixtures",
        "voices": VOICES, "noise_seed": SEED, "sample_rate": RATE,
        "span_source": "Clean PCM >= 66/32768 before normalization and mixing, end exclusive",
        "samples": samples,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    manifest = generate_corpus(parser.parse_args().output_dir)
    print(manifest, hashlib.sha256(manifest.read_bytes()).hexdigest())

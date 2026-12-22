import type { EditableParameters } from '../contracts/desktop';
import { PARAMETER_SCHEMA } from './presetCatalog.generated';

export type ParameterKey = keyof EditableParameters;

const PROFILE_COPY: Record<
  NonNullable<EditableParameters['recognition_profile']>,
  { label: string; description: string }
> = {
  standard: { label: '标准', description: '按当前预设识别，不额外复听。' },
  smart: { label: '智能场景', description: '按需复听词表近音、术语错断和切窗冲突。' },
  precision: {
    label: '极致精度',
    description: '在智能场景基础上增加文件内动态词和跨窗口漏字复听，耗时更长。',
  },
};

export const RECOGNITION_PROFILES = PARAMETER_SCHEMA.properties.recognition_profile.enum.map(
  (id) => ({ id, ...PROFILE_COPY[id] }),
);

export const PARAMETER_GROUPS: Array<{ title: string; description: string; keys: ParameterKey[] }> =
  [
    {
      title: '识别与对齐',
      description: '识别语言决定语音解码，识别模式决定文本排版。',
      keys: [
        'recognition_profile',
        'language',
        'word_timestamps',
        'chunk_length',
        'max_new_tokens',
      ],
    },
    {
      title: '上下文与提示词',
      description: '提供与音频相关的人名和背景，帮助模型识别专业用词。',
      keys: ['initial_prompt', 'hotwords'],
    },
    {
      title: '语音检测与分段',
      description: '关闭语音检测后，以下分段设置仍保留，转录时按识别窗口切分音频。',
      keys: [
        'vad_filter',
        'vad_threshold',
        'vad_neg_threshold',
        'min_speech_duration_ms',
        'max_speech_duration_s',
        'min_silence_duration_ms',
        'speech_pad_ms',
      ],
    },
  ];

export const PARAMETER_COPY: Record<
  ParameterKey,
  { label: string; help: string; nullLabel?: string }
> = {
  recognition_profile: {
    label: '识别策略',
    help: '局部复听需要词级时间戳，生成 SRT 时会自动启用。',
  },
  language: {
    label: '识别语言',
    help: '多语言录音建议使用自动检测，单一语言可手动指定。',
    nullLabel: '自动检测',
  },
  initial_prompt: {
    label: '初始提示词',
    help: '背景提示应用到每个识别窗口，最多 4000 字符。',
    nullLabel: '不使用提示词',
  },
  hotwords: {
    label: '术语提示',
    help: '人名、术语可分行输入，与背景提示共同提供给识别模型。',
    nullLabel: '不使用术语提示',
  },
  vad_filter: { label: '启用语音活动检测', help: '过滤静音并按语音片段处理。' },
  vad_threshold: { label: '语音起点阈值', help: '高于此概率视为语音。' },
  vad_neg_threshold: {
    label: '语音结束阈值',
    help: '低于此概率视为静音；自动值跟随起点阈值。',
    nullLabel: '自动跟随起点',
  },
  min_speech_duration_ms: { label: '最短语音片段（毫秒）', help: '短于该值的语音片段会被过滤。' },
  max_speech_duration_s: {
    label: '最长语音片段（秒）',
    help: '限制语音分段，实际长度还受识别窗口限制。',
  },
  min_silence_duration_ms: {
    label: '分段静音长度（毫秒）',
    help: '连续静音达到该长度后分割语音。',
  },
  speech_pad_ms: {
    label: '语音两侧留白（毫秒）',
    help: '为检测到的语音保留首尾音频，避免切掉边缘发音。',
  },
  max_new_tokens: {
    label: '每窗口最大新 token 数',
    help: '生成达到上限时自动拆小片段重试，仍无法完成时会提示错误。',
    nullLabel: '模型默认上限',
  },
  chunk_length: { label: '识别窗口长度（秒）', help: '每次解码使用的音频窗口，默认 30 秒。' },
  word_timestamps: {
    label: '词级时间戳',
    help: '共用 ForcedAligner 对齐中、英、日等 11 种语言。生成 SRT 时始终启用。',
  },
};

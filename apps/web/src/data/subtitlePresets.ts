import type { PresetId, SubtitleParameters } from '../contracts/desktop';
import { getPreset, PRESETS } from './presets';
import { SUBTITLE_STYLES } from './subtitleStyles.generated';

export interface SubtitlePresetDefinition {
  id: `srt_${PresetId}`;
  basePresetId: PresetId;
  label: string;
  language: '中文' | 'English';
  summary: string;
  subtitleParameters: SubtitleParameters;
}

export type SubtitleStyleId = (typeof SUBTITLE_STYLES)[number]['id'] | 'custom';

export const STYLE_OPTIONS = [
  ...SUBTITLE_STYLES.map(({ id, label }) => ({ id, label })),
  { id: 'custom', label: '自定义' } as const,
];

function language(id: PresetId) {
  return getPreset(id).language === '中文' ? 'zh' : 'en';
}

const subtitlesCopy: Record<PresetId, string> = {
  cn: '中文断句与标点',
  cn2: '中文排版与重复清理',
  en_v1: '英文断句与大小写',
  en_v2: '英文排版与重复清理',
};

export const SUBTITLE_PRESETS: SubtitlePresetDefinition[] = PRESETS.map((preset) => ({
  id: `srt_${preset.id}`,
  basePresetId: preset.id,
  label: preset.label,
  language: preset.language,
  summary: subtitlesCopy[preset.id],
  subtitleParameters: { ...SUBTITLE_STYLES[0][language(preset.id)] },
}));

// The six numeric parameters remain the only persisted layout and task snapshot.
export function subtitleStyleFor(id: PresetId, parameters: SubtitleParameters): SubtitleStyleId {
  const lang = language(id);
  return (
    SUBTITLE_STYLES.find((style) =>
      Object.entries(style[lang]).every(
        ([key, value]) => parameters[key as keyof SubtitleParameters] === value,
      ),
    )?.id ?? 'custom'
  );
}

export function subtitleLayout(
  id: PresetId,
  style: SubtitleStyleId,
  custom: SubtitleParameters,
): SubtitleParameters {
  if (style === 'custom') return { ...custom };
  const definition = SUBTITLE_STYLES.find((item) => item.id === style);
  if (!definition) throw new Error('未知字幕风格');
  return { ...definition[language(id)] };
}

export function getSubtitlePreset(basePresetId: PresetId): SubtitlePresetDefinition {
  const preset = SUBTITLE_PRESETS.find((item) => item.basePresetId === basePresetId);
  if (preset === undefined) throw new Error(`Unknown subtitle preset: ${basePresetId}`);
  return preset;
}

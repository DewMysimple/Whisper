import { RotateCcw, SlidersHorizontal } from 'lucide-react';
import { useState } from 'react';

import type { SubtitleParameters } from '../contracts/desktop';
import { subtitleLayout, subtitleStyleFor, type SubtitleStyleId } from '../data/subtitlePresets';
import { isSubtitleParameters } from '../state/persistence';
import { useWorkspace } from '../state/workspace';
import { SubtitleStylePicker } from './SubtitleStylePicker';

const SUBTITLE_FIELDS: Array<{
  key: keyof SubtitleParameters;
  label: string;
  min: number;
  max: number;
  step: number;
  help: string;
  unit: string;
}> = [
  {
    key: 'max_characters_per_line',
    label: '每行最多字符',
    min: 8,
    max: 84,
    step: 1,
    help: '超过后优先在标点或空格处换行。',
    unit: '字符',
  },
  {
    key: 'max_lines_per_cue',
    label: '每条最多行数',
    min: 1,
    max: 3,
    step: 1,
    help: '控制单条字幕在画面中的最大行数。',
    unit: '行',
  },
  {
    key: 'min_cue_duration_ms',
    label: '最短显示时长',
    min: 250,
    max: 5000,
    step: 50,
    help: '用于识别过短字幕并辅助排版。',
    unit: '毫秒',
  },
  {
    key: 'max_cue_duration_ms',
    label: '最长显示时长',
    min: 1000,
    max: 15000,
    step: 100,
    help: '结合阅读速度决定长句拆分。',
    unit: '毫秒',
  },
  {
    key: 'max_characters_per_second',
    label: '最大阅读速度',
    min: 5,
    max: 40,
    step: 1,
    help: '目标阅读速度，密集对白可能超出。',
    unit: '字符/秒',
  },
  {
    key: 'cue_gap_ms',
    label: '字幕间隔',
    min: 0,
    max: 1000,
    step: 10,
    help: '尽量在相邻字幕之间留出空隙。',
    unit: '毫秒',
  },
];

export function SubtitleParameterEditor() {
  const presetId = useWorkspace((state) => state.selectedPresetId);
  const parameters = useWorkspace((state) => state.subtitleParameters);
  const applyLayout = useWorkspace((state) => state.setSubtitleParameters);
  const setParameter = useWorkspace((state) => state.setSubtitleParameter);
  const [manual, setManual] = useState(false);
  const [saved, setSaved] = useState<SubtitleParameters>();
  const [draft, setDraft] = useState<{ key: keyof SubtitleParameters; text: string }>();
  const style = manual ? 'custom' : subtitleStyleFor(presetId, parameters);
  const invalid =
    draft &&
    (!draft.text || !isSubtitleParameters({ ...parameters, [draft.key]: Number(draft.text) }));
  function choose(next: SubtitleStyleId) {
    if (style === next) return;
    if (style === 'custom') setSaved(parameters);
    setManual(next === 'custom');
    applyLayout(subtitleLayout(presetId, next, saved ?? parameters));
  }

  return (
    <>
      <div className="parameter-heading subtitle-parameter-heading">
        <div className="parameter-heading-copy">
          <SlidersHorizontal size={17} />
          <strong>SRT 排版参数</strong>
        </div>
        {style !== 'standard' && (
          <button className="quiet-button" onClick={() => choose('standard')} type="button">
            <RotateCcw size={14} /> 恢复标准排版
          </button>
        )}
      </div>
      <SubtitleStylePicker
        value={style}
        onChange={choose}
        label="字幕风格"
        parameters={parameters}
      />
      <div className="parameter-grid subtitle-parameter-grid">
        {SUBTITLE_FIELDS.map((field) => (
          <label className="parameter-field subtitle-parameter-field" key={field.key}>
            <span className="parameter-field-label">
              <span>{field.label}</span>
              <em>{field.unit}</em>
            </span>
            <input
              aria-label={field.label}
              max={field.max}
              min={field.min}
              aria-invalid={draft?.key === field.key && invalid}
              onChange={(event) => {
                setDraft({ key: field.key, text: event.target.value });
                if (event.target.value !== '') setParameter(field.key, Number(event.target.value));
              }}
              onBlur={() => setDraft(undefined)}
              step={field.step}
              type="number"
              value={draft?.key === field.key ? draft.text : parameters[field.key]}
            />
            {draft?.key === field.key && invalid ? (
              <small role="alert" className="subtitle-error">
                请输入 {field.min}–{field.max} 范围内的有效值，最短时长不能超过最长时长。
              </small>
            ) : (
              <small>{field.help}</small>
            )}
          </label>
        ))}
      </div>
    </>
  );
}

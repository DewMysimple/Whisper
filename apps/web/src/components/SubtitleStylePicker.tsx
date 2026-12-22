import type { SubtitleParameters } from '../contracts/desktop';
import { STYLE_OPTIONS, type SubtitleStyleId } from '../data/subtitlePresets';
import './subtitle-layout.css';

export function SubtitleStylePicker({
  value,
  onChange,
  disabled,
  label,
  parameters,
}: {
  value: SubtitleStyleId;
  onChange: (style: SubtitleStyleId) => void;
  disabled?: boolean;
  label: string;
  parameters: SubtitleParameters;
}) {
  const {
    max_characters_per_line: width,
    max_lines_per_cue: lines,
    max_characters_per_second: cps,
    min_cue_duration_ms: min,
    max_cue_duration_ms: max,
    cue_gap_ms: gap,
  } = parameters;
  const fullSeconds = Math.ceil(((width * lines) / cps) * 10) / 10;
  return (
    <div className="subtitle-style-picker">
      <div className="subtitle-style-options" role="group" aria-label={label}>
        {STYLE_OPTIONS.map(({ id, label: name }) => (
          <button
            type="button"
            key={id}
            disabled={disabled}
            aria-pressed={value === id}
            onClick={() => onChange(id)}
          >
            {name}
          </button>
        ))}
      </div>
      <span className="subtitle-layout-hint" aria-live="polite">
        每行 {width} 字符 · 最多 {lines} 行 · {min / 1000}–{max / 1000} 秒 · 间隔 {gap} 毫秒
        <span>
          按每秒 {cps} 字符，读完 {width * lines} 字符约需 {fullSeconds} 秒
          {fullSeconds > max / 1000 ? '，建议减少每行字符或延长显示时间。' : '。'}
        </span>
      </span>
    </div>
  );
}

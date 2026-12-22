import { useEffect, useId, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import type { EditableParameters } from '../contracts/desktop';
import {
  PARAMETER_COPY,
  RECOGNITION_PROFILES,
  type ParameterKey,
} from '../data/parameterPresentation';
import { DEFAULT_RECOGNITION_PROFILE } from '../state/parameterProfiles';
import { isParameterValue, PARAMETER_RULES } from '../state/parameterValidation';
import { useWorkspace } from '../state/workspace';
import { supportsAlignment, supportedLanguages } from '../data/models';
import { IconButton } from './Button';
import { ProjectGlossary } from './ProjectGlossary';
import { RoundedSelect } from './RoundedSelect';

const languageNames = new Intl.DisplayNames(['zh-CN'], { type: 'language' });

function inputValue(value: unknown): string {
  if (value === null) return '';
  return String(value);
}

export function ParameterField({ name }: { name: ParameterKey }) {
  const modelId = useWorkspace((s) => s.selectedModelId);
  const value = useWorkspace((s) => s.parameters[name]);
  const customized = useWorkspace((s) => Object.hasOwn(s.overrides, name));
  const setParameter = useWorkspace((s) => s.setParameter);
  const resetParameter = useWorkspace((s) => s.resetParameter);
  const srtEnabled = useWorkspace((s) => s.output.srtEnabled);
  const wordAlignment = useWorkspace((s) => s.parameters.word_timestamps || s.output.srtEnabled);
  const vadEnabled = useWorkspace((s) => s.parameters.vad_filter);
  const id = useId();
  const copy = PARAMETER_COPY[name];
  const schema = PARAMETER_RULES[name];
  const rule = schema.anyOf?.[0] ?? schema;
  const [draft, setDraft] = useState(inputValue(value));
  const [error, setError] = useState('');
  const [editingEmpty, setEditingEmpty] = useState(false);
  useEffect(() => {
    setDraft(inputValue(value));
    setError('');
    setEditingEmpty(false);
  }, [value]);
  const locked = name === 'word_timestamps' && srtEnabled;
  const inactive =
    !vadEnabled &&
    [
      'vad_threshold',
      'vad_neg_threshold',
      'min_speech_duration_ms',
      'max_speech_duration_s',
      'min_silence_duration_ms',
      'speech_pad_ms',
    ].includes(name);
  const isText = name === 'initial_prompt' || name === 'hotwords';
  const profile = name === 'recognition_profile' ? (value ?? DEFAULT_RECOGNITION_PROFILE) : null;
  const save = () => {
    const next = isText ? draft : draft.trim() === '' ? NaN : Number(draft);
    if (!isParameterValue(name, next)) {
      const hint = isText
        ? '内容超过长度或包含无效字符。'
        : `请输入 ${rule.minimum}–${rule.maximum} 之间的${rule.type === 'integer' ? '整数' : '数值'}。`;
      setError(`尚未应用：${hint}`);
      return;
    }
    setError('');
    setParameter(name, next as EditableParameters[ParameterKey]);
  };
  const shared = {
    id,
    'aria-label': copy.label,
    'aria-describedby': `${id}-help`,
    'aria-invalid': Boolean(error),
  };
  const field = (
    <div className={`config-field ${customized ? 'is-custom' : ''}`}>
      <div className="config-field-heading">
        {profile ? <strong id={id}>{copy.label}</strong> : <label htmlFor={id}>{copy.label}</label>}
        <span>{customized ? '自定义' : '默认'}</span>
        {customized && (
          <IconButton label={`恢复${copy.label}默认值`} onClick={() => resetParameter(name)}>
            <RotateCcw size={14} />
          </IconButton>
        )}
      </div>
      <code>{name}</code>
      {name !== 'language' && schema.anyOf && (
        <RoundedSelect
          label={`${copy.label}模式`}
          value={value === null && !editingEmpty ? 'auto' : 'manual'}
          onChange={(mode) => {
            if (mode === 'auto') {
              setEditingEmpty(false);
              setError('');
              setDraft('');
              setParameter(name, null);
            } else if (isText) {
              if (value !== null || editingEmpty) return;
              setEditingEmpty(true);
              setDraft('');
            } else {
              if (name === 'max_new_tokens') resetParameter(name);
              else setParameter(name, rule.minimum ?? 0);
            }
          }}
          options={[
            { id: 'auto', label: copy.nullLabel ?? '自动' },
            { id: 'manual', label: '手动设置' },
          ]}
        />
      )}
      {profile ? (
        <div
          className="config-recognition-profiles"
          role="radiogroup"
          aria-labelledby={id}
          aria-describedby={`${id}-help`}
        >
          {RECOGNITION_PROFILES.map((option) => (
            <label key={option.id}>
              <input
                type="radio"
                name={id}
                value={option.id}
                checked={option.id === profile}
                onChange={() => setParameter('recognition_profile', option.id)}
                aria-label={option.label}
                aria-describedby={`${id}-${option.id}`}
              />
              <strong>{option.label}</strong>
              <small id={`${id}-${option.id}`}>{option.description}</small>
            </label>
          ))}
        </div>
      ) : name === 'language' ? (
        <RoundedSelect
          label={copy.label}
          id={id}
          describedBy={`${id}-help`}
          value={String(value ?? 'auto')}
          onChange={(code) => setParameter('language', code === 'auto' ? null : code)}
          options={[
            { id: 'auto', label: '自动检测' },
            ...supportedLanguages(modelId).map((code) => ({
              id: code,
              label: `${languageNames.of(code)} · ${code}${wordAlignment && !supportsAlignment(modelId, code) ? '（不支持对齐）' : ''}`,
              disabled: wordAlignment && !supportsAlignment(modelId, code),
            })),
          ]}
        />
      ) : rule.type === 'boolean' ? (
        <label className="config-toggle">
          <input
            {...shared}
            checked={locked || Boolean(value)}
            disabled={locked}
            type="checkbox"
            onChange={(e) => setParameter(name, e.target.checked)}
          />
          <span>{locked ? 'SRT 输出要求启用' : value ? '启用' : '关闭'}</span>
        </label>
      ) : (
        (value !== null || editingEmpty) &&
        (isText ? (
          <textarea
            {...shared}
            rows={3}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={save}
          />
        ) : (
          <input
            {...shared}
            type="text"
            inputMode="decimal"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={save}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                save();
                e.currentTarget.blur();
              }
            }}
          />
        ))
      )}
      <p id={`${id}-help`}>
        {profile && profile !== DEFAULT_RECOGNITION_PROFILE && !wordAlignment
          ? '当前仅常规识别。启用词级时间戳或输出 SRT 后才能复听。'
          : copy.help}
        {name === 'language' &&
        wordAlignment &&
        typeof value === 'string' &&
        !supportsAlignment(modelId, value)
          ? ' 当前语言不支持逐词对齐，请重新选择。'
          : ''}
        {inactive ? ' 当前设置下暂不参与处理，数值仍会保存。' : ''}
      </p>
      {error && (
        <p className="config-field-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
  if (name !== 'hotwords') return field;
  return (
    <>
      {field}
      <ProjectGlossary
        current={typeof value === 'string' ? value : ''}
        manualError={Boolean(error)}
        onApply={(text) => setParameter('hotwords', text)}
      />
    </>
  );
}

import { useState } from 'react';
import { BookOpen, ChevronDown, Trash2 } from 'lucide-react';
import {
  appendGlossary,
  extractCandidates,
  GLOSSARY_LIMIT,
  GLOSSARY_NAME_LIMIT,
  glossaryTerms,
  HOTWORD_LIMIT,
  readGlossaries,
  type Glossary,
} from '../state/glossary';
import { isParameterValue } from '../state/parameterValidation';
import { workspaceStorageKey } from '../state/workspacePersistence';
import { Button, IconButton } from './Button';
import { RoundedSelect } from './RoundedSelect';
import { useTimedConfirmation } from './useTimedConfirmation';

// Do not include the library or the source material in exported preferences or task snapshots.
const storageKey = `${workspaceStorageKey}.glossaries.v1`;
const empty = { name: '', text: '' };

export function ProjectGlossary({
  current,
  manualError,
  onApply,
}: {
  current: string;
  manualError: boolean;
  onApply: (text: string) => void;
}) {
  const [library, setLibrary] = useState(() => readGlossaries(storageKey));
  const [selected, setSelected] = useState(empty);
  const [draft, setDraft] = useState(empty);
  const [source, setSource] = useState('');
  const [notice, setNotice] = useState('');
  const [armed, setArmed] = useTimedConfirmation<{ key: string }>();
  const terms = glossaryTerms(draft.text);
  const text = terms.join('\n');
  const name = draft.name.trim();
  const merged = appendGlossary(current, terms);
  const dirty = draft.text !== selected.text || draft.name !== selected.name;
  const valid = isParameterValue('hotwords', text);
  const conflict = name !== selected.name && library?.some((item) => item.name === name);
  const full = name !== selected.name && library?.length === GLOSSARY_LIMIT;
  const warning = !valid
    ? `整理后超过 ${HOTWORD_LIMIT} 字符或含无效字符，请缩短词表或检查内容。`
    : conflict
      ? '名称已存在，请改名或加载原词表再编辑。'
      : full
        ? `最多保存 ${GLOSSARY_LIMIT} 份词表，请先删除不再使用的词表。`
        : !isParameterValue('hotwords', merged)
          ? `合并后超过 ${HOTWORD_LIMIT} 字符，请减少词条。原提示已保留。`
          : '';

  function load(item: Glossary) {
    setSelected(item);
    setDraft(item);
    setNotice('');
    setArmed(null);
  }

  function edit(changes: Partial<Glossary>) {
    setDraft({ ...draft, ...changes });
    setNotice('');
    setArmed(null);
  }

  function persist(items: Glossary[], item: Glossary, message: string) {
    try {
      localStorage.setItem(storageKey, JSON.stringify(items));
      setLibrary(items);
      load(item);
      setNotice(message);
    } catch {
      setNotice('写入本机失败，请检查存储空间。原词表已保留。');
    }
  }

  function save() {
    if (!library) return;
    const item = { name, text };
    const items = [item, ...library.filter((entry) => entry.name !== name)];
    persist(items, item, '已保存到本机。');
  }

  function remove() {
    if (!library) return;
    if (!armed) return setArmed({ key: 'delete-glossary' });
    persist(
      library.filter((entry) => entry.name !== selected.name),
      empty,
      '已删除词表。已添加的术语提示仍保留。',
    );
  }

  function extract() {
    const candidates = extractCandidates(source);
    const next = appendGlossary(text, candidates);
    edit({ text: next });
    setNotice(next === text ? '未找到新词条。' : '候选词已加入词表，请检查后再使用。');
  }

  return (
    <details className="project-glossary">
      <summary>
        <BookOpen size={16} aria-hidden="true" />
        项目术语表
        <span>{library?.length ? `已保存 ${library.length} 份` : '跨模型与识别模式复用'}</span>
        <ChevronDown size={16} aria-hidden="true" />
      </summary>
      <div className="glossary-editor">
        <p className="config-description">
          保存或加载词表不会改变识别设置。添加时保留当前提示的拼写，之后仍可手动修改或关闭。
        </p>
        {library === null ? (
          <p role="alert">无法读取本机词表，已暂停保存。仍可临时整理和添加术语。</p>
        ) : (
          <div className="glossary-row">
            <RoundedSelect
              label="加载项目术语表"
              value={selected.name}
              disabled={dirty}
              options={[
                { id: '', label: '新建词表' },
                ...library.map((item) => ({ id: item.name, label: item.name })),
              ]}
              onChange={(value) => load(library.find((item) => item.name === value) ?? empty)}
            />
            <input
              aria-label="词表名称"
              type="text"
              maxLength={GLOSSARY_NAME_LIMIT}
              placeholder="词表名称"
              value={draft.name}
              onChange={(event) => edit({ name: event.target.value })}
            />
            <Button
              disabled={!dirty || !name || !text || !valid || conflict || full}
              onClick={save}
            >
              {selected.name && selected.name !== name ? '另存词表' : '保存词表'}
            </Button>
            {dirty ? (
              <Button onClick={() => load(selected)}>放弃修改</Button>
            ) : (
              selected.name && (
                <IconButton
                  tone="danger"
                  label={armed ? '确认删除词表' : '删除词表'}
                  aria-pressed={Boolean(armed)}
                  data-confirm-action="delete-glossary"
                  onClick={remove}
                >
                  <Trash2 size={16} />
                </IconButton>
              )
            )}
          </div>
        )}
        <textarea
          aria-label="词表内容"
          placeholder="每行一个词条，也可用逗号、分号或顿号分隔"
          rows={4}
          value={draft.text}
          onChange={(event) => edit({ text: event.target.value })}
        />
        <div className="glossary-row">
          <span className="config-description">
            {terms.length} 个词条 · {Array.from(text).length} / {HOTWORD_LIMIT} 字符
          </span>
          <Button
            disabled={!current || manualError}
            onClick={() => edit({ text: glossaryTerms([current, text].join('\n')).join('\n') })}
          >
            导入当前提示
          </Button>
          <Button disabled={draft.text === text} onClick={() => edit({ text })}>
            整理去重
          </Button>
          <Button
            variant="primary"
            surface="flat"
            disabled={
              manualError || !valid || merged === current || !isParameterValue('hotwords', merged)
            }
            onClick={() => {
              onApply(merged);
              setNotice('已添加到当前模型与识别模式的术语提示。');
            }}
          >
            添加到术语提示
          </Button>
        </div>
        {warning && <p role="alert">{warning}</p>}
        {notice && (
          <p className="config-description" role="status">
            {notice}
          </p>
        )}
        {armed && <p role="alert">再次点击删除图标，确认删除当前词表。</p>}
        <details className="glossary-extraction">
          <summary>从文稿提取候选词</summary>
          <textarea
            aria-label="待提取文稿"
            rows={3}
            value={source}
            onChange={(event) => setSource(event.target.value)}
            placeholder="粘贴文稿，提取引号或书名号内的词语，以及含大写字母的英文专名"
          />
          <div className="glossary-row">
            <span className="config-description">仅在本机提取，文稿不会保存。</span>
            <Button disabled={!source.trim()} onClick={extract}>
              提取到词表
            </Button>
          </div>
        </details>
      </div>
    </details>
  );
}

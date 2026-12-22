import { FolderOpen, Subtitles, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { desktopBridge } from '../bridge';
import type { TaskSnapshot } from '../contracts/desktop';
import { subtitleLayout, subtitleStyleFor, type SubtitleStyleId } from '../data/subtitlePresets';
import { isSubtitleParameters } from '../state/persistence';
import { useWorkspace } from '../state/workspace';
import { errorMessage } from '../state/workspaceDraft';
import { Button } from './Button';
import { ConfirmDialog } from './ConfirmDialog';
import { SubtitleStylePicker } from './SubtitleStylePicker';
import './subtitle-layout.css';

const preview = desktopBridge.mode === 'mock';
const unavailable = '本地 Worker 尚未就绪，请稍后重试。';

export function SubtitleReflow({ task, sources }: { task: TaskSnapshot; sources: string[] }) {
  const ready = useWorkspace((state) => state.hostStatus.state === 'ready');
  const custom = useWorkspace((state) => state.subtitleParameters);
  const original = task.draft?.subtitleParameters;
  const [style, setStyle] = useState<SubtitleStyleId>(() => {
    if (!isSubtitleParameters(original)) return 'standard';
    const previous = subtitleStyleFor(task.presetId, original);
    return previous === 'custom' ? 'standard' : previous;
  });
  const parameters = subtitleLayout(task.presetId, style, custom);
  const [busy, setBusy] = useState<string>();
  const [files, setFiles] = useState<Record<string, string>>({});
  const [error, setError] = useState<{ source: string; message: string }>();
  async function run(source: string, openPath?: string) {
    if (!ready || busy) return;
    setBusy(source);
    setError(undefined);
    try {
      if (openPath) {
        await desktopBridge.openOutputDirectory(openPath);
      } else {
        const { path } = await desktopBridge.reflowSubtitle(source, parameters);
        setFiles((previous) => ({ ...previous, [source]: path }));
      }
    } catch (reason) {
      setError({
        source,
        message: (openPath ? '打开目录失败：' : '重排失败：') + errorMessage(reason),
      });
    } finally {
      setBusy(undefined);
    }
  }

  return (
    <section className="detail-section subtitle-reflow" aria-label="字幕重排">
      <h3>
        <Subtitles size={16} /> 字幕重排
      </h3>
      <span className="subtitle-note">
        使用本机 7 天内的逐词缓存，另存到原稿旁。遇到同名文件会自动编号，原稿保留。
      </span>
      <SubtitleStylePicker
        label="重排风格"
        value={style}
        onChange={setStyle}
        parameters={parameters}
        disabled={!!busy}
      />
      {style === 'custom' && (
        <span className="subtitle-note">自定义沿用转录工作台当前的 SRT 排版参数。</span>
      )}
      {!ready && (
        <span className="subtitle-error" role="status">
          {unavailable}
        </span>
      )}
      {sources.map((source) => {
        const media = task.mediaStates?.find((item) => item.outputPaths?.includes(source));
        const missing =
          media?.outputAudit === 'missing' || (!media && task.outputAvailability === 'missing');
        const path = files[source];
        return (
          <div key={source} className="subtitle-source">
            <div className="subtitle-file-row">
              <code>{source}</code>
              <Button disabled={!ready || !!busy || missing} onClick={() => void run(source)}>
                {busy === source ? '正在处理…' : '重排并另存'}
              </Button>
            </div>
            {missing && <span className="subtitle-error">原输出已丢失或不完整，无法重排。</span>}
            {path && (
              <div className="subtitle-file-row" role="status">
                <code>
                  {preview ? '预览模拟 · 未写入磁盘' : '已另存'} · {path}
                </code>
                <Button disabled={!!busy || !ready} onClick={() => void run(source, path)}>
                  <FolderOpen size={15} />
                  打开目录
                </Button>
              </div>
            )}
            {error?.source === source && (
              <span role="alert" className="subtitle-error">
                {error.message}
              </span>
            )}
          </div>
        );
      })}
    </section>
  );
}

export function SubtitleCacheSettings() {
  const ready = useWorkspace((state) => state.hostStatus.state === 'ready');
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ failed: boolean; message: string }>();
  async function clear() {
    if (busy) return;
    if (!ready) {
      setResult({ failed: true, message: unavailable });
      setConfirm(false);
      return;
    }
    setBusy(true);
    try {
      const { removed } = await desktopBridge.clearSubtitleCache();
      setResult({
        failed: false,
        message: `${preview ? '预览模拟 · ' : ''}已清理 ${removed} 条字幕缓存。`,
      });
    } catch (reason) {
      setResult({ failed: true, message: '清理失败：' + errorMessage(reason) });
    } finally {
      setBusy(false);
      setConfirm(false);
    }
  }
  return (
    <section
      className="panel settings-card subtitle-cache-settings"
      aria-labelledby="subtitle-cache-title"
    >
      <div>
        <p className="step-label">SUBTITLE CACHE</p>
        <h2 id="subtitle-cache-title">本机字幕缓存</h2>
        <p>
          生成 SRT 时在本机缓存逐词文本和时间戳，有效期 7 天。可在任务详情中重排字幕，无需重新识别。
        </p>
        {!ready && <span className="subtitle-error">{unavailable}</span>}
        {result && (
          <span
            role={result.failed ? 'alert' : 'status'}
            className={result.failed ? 'subtitle-error' : 'subtitle-note'}
          >
            {result.message}
          </span>
        )}
      </div>
      <Button
        disabled={busy || !ready}
        onClick={() => {
          setResult(undefined);
          setConfirm(true);
        }}
      >
        <Trash2 size={15} />
        清理字幕缓存
      </Button>
      <ConfirmDialog
        open={confirm}
        title="确认清理字幕缓存"
        tone="danger"
        description="清理后，已有字幕需要重新转录才能再次重排。原字幕、媒体文件和任务历史都会保留。"
        confirmLabel="确认清理"
        onConfirm={() => void clear()}
        onCancel={() => setConfirm(false)}
        pending={busy}
        pendingLabel="正在清理…"
      />
    </section>
  );
}

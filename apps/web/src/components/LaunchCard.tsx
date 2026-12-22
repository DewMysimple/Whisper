import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Files,
  FolderOutput,
  Play,
  Settings2,
  Trash2,
} from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';

import { getPreset } from '../data/presets';
import { alignmentProblem, getModelLabel } from '../data/models';
import { formatMediaDuration, summarizeInputDurations } from '../state/mediaDuration';
import { useWorkspace } from '../state/workspace';
import { CardButton } from './CardButton';
import { Button } from './Button';
import { ConfirmDialog } from './ConfirmDialog';
import { useStartPreparation } from './useStartPreparation';

function durationChecklistLabel(knownSeconds: number, unknownCount: number): string {
  const roundedSeconds = Math.max(0, Math.round(knownSeconds));
  const exactSeconds = `${roundedSeconds.toLocaleString('zh-CN')} 秒`;
  if (unknownCount > 0) {
    return roundedSeconds > 0
      ? `${formatMediaDuration(roundedSeconds)} · 已知 ${exactSeconds}，另有 ${unknownCount} 个未知`
      : `${unknownCount} 个媒体时长未知`;
  }
  return `${formatMediaDuration(roundedSeconds)} · ${exactSeconds}`;
}

const CONFLICT_POLICY_LABEL = {
  confirm_overwrite: '覆盖',
  confirm_skip: '跳过',
  auto_rename: '重命名',
} as const;

const HOST_STATUS_LABEL = {
  starting: '本地 Worker 启动中',
  ready: '本地 Worker 已就绪',
  stopping: '本地 Worker 正在停止',
  stopped: '本地 Worker 已停止',
  failed: '本地 Worker 连接失败',
} as const;

function focusChecklistTarget(panelSelector: string, controlSelector: string): void {
  const panel = document.querySelector<HTMLElement>(panelSelector);
  if (panel === null) return;
  panel.querySelector<HTMLElement>(controlSelector)?.focus({ preventScroll: true });
}

function preserveChecklistScrollbarSpace(panel: HTMLDivElement): void {
  const { width, height } = panel.getBoundingClientRect();
  if (!width || !height) return;

  const text = panel.querySelectorAll(
    '.preflight-key, .preflight-copy strong, .preflight-multiline',
  );
  const isClamped = Array.from(text).some(
    (item) => item.scrollWidth > item.clientWidth || item.scrollHeight > item.clientHeight,
  );
  if (!isClamped) {
    panel.removeAttribute('data-checklist-scrollbar');
    return;
  }

  // Let the native scrollbar measure the original wrapping at the full panel width.
  const probe = panel.cloneNode(true) as HTMLDivElement;
  probe.inert = true;
  probe.setAttribute('aria-hidden', 'true');
  probe.removeAttribute('data-checklist-scrollbar');
  probe.classList.add('preflight-overflow-measure');
  probe.style.inlineSize = `${width}px`;
  probe.style.blockSize = `${height}px`;
  probe.querySelectorAll('[id]').forEach((element) => element.removeAttribute('id'));
  panel.after(probe);
  const needsSpace = probe.offsetWidth > probe.clientWidth;
  probe.remove();
  panel.toggleAttribute('data-checklist-scrollbar', needsSpace);
}

export function LaunchCard() {
  const launchPanel = useRef<HTMLDivElement>(null);
  const inputs = useWorkspace((state) => state.inputs);
  const checkingMedia = useWorkspace((state) => state.pendingImports.length > 0);
  const selectedPresetId = useWorkspace((state) => state.selectedPresetId);
  const overrides = useWorkspace((state) => state.overrides);
  const startTask = useWorkspace((state) => state.startTask);
  const clearInputs = useWorkspace((state) => state.clearInputs);
  const hostStatus = useWorkspace((state) => state.hostStatus);
  const startingTask = useWorkspace((state) => state.startingTask);
  const preparation = useStartPreparation();
  const output = useWorkspace((state) => state.output);
  const profileMode = useWorkspace((state) => state.profileMode);
  const activeView = useWorkspace((state) => state.activeView);
  const setActiveView = useWorkspace((state) => state.setActiveView);
  const setTaskWorkspaceMode = useWorkspace((state) => state.setTaskWorkspaceMode);
  const selectedModelId = useWorkspace((state) => state.selectedModelId);
  const pendingOverwrite = useWorkspace((state) => state.pendingOverwrite);
  const pendingShutdownStart = useWorkspace((state) => state.pendingShutdownStart);
  const finishAction = useWorkspace((state) => state.finishAction);
  const [presetConfirmationOpen, setPresetConfirmationOpen] = useState(false);
  const hasInvalidInput = inputs.some((input) => !input.valid);
  const needsOutputRoot = output.mode === 'custom' && output.rootDirectory === null;
  const hasOutputTarget = output.txtEnabled || output.markdownEnabled || output.srtEnabled;
  const selectedOutputFormats =
    profileMode === 'subtitle'
      ? [output.srtEnabled ? 'SRT' : null, output.txtEnabled ? 'TXT' : null]
      : [output.txtEnabled ? 'TXT' : null, output.markdownEnabled ? 'MD' : null];
  const outputSummary = selectedOutputFormats.filter((format) => format !== null).join(' · ');
  const alignmentError = useWorkspace((state) =>
    alignmentProblem(state.selectedModelId, state.parameters, state.output.srtEnabled),
  );
  const canStart =
    !alignmentError &&
    inputs.length > 0 &&
    !hasInvalidInput &&
    !needsOutputRoot &&
    hasOutputTarget &&
    hostStatus.state === 'ready' &&
    !checkingMedia &&
    !startingTask &&
    pendingOverwrite === null &&
    pendingShutdownStart === null;
  const needsPresetConfirmation = selectedPresetId === 'cn' || selectedPresetId === 'en_v1';
  const preset = getPreset(selectedPresetId);
  const mediaCount = inputs.reduce((total, input) => total + (input.mediaCount ?? 1), 0);
  const durationSummary = summarizeInputDurations(inputs);
  const durationChecklist = durationChecklistLabel(
    durationSummary.knownSeconds,
    durationSummary.unknownCount,
  );
  const usesCustomOutput = output.mode === 'custom';
  const outputLocationLabel = usesCustomOutput
    ? (output.rootDirectory ?? '尚未选择自选目录')
    : output.mode === 'source'
      ? '跟随每个媒体文件'
      : '媒体旁的分类文件夹';
  const presetSummary = `${preset.label}${Object.keys(overrides).length > 0 ? ' · 自定义参数' : ''}`;
  const modelSummary = `${getModelLabel(selectedModelId)} · 本地离线处理`;
  const mediaSummary = `${inputs.length} 项输入来源 · ${durationChecklist}`;
  const conflictPolicyLabel = CONFLICT_POLICY_LABEL[output.conflictPolicy];
  const executionLabel = '原声转录';
  const finishActionLabel = finishAction === 'shutdown' ? '完成后关机' : '完成后无操作';
  const checklistPending = pendingOverwrite !== null || pendingShutdownStart !== null;
  const checklistStatus = startingTask
    ? preparation.label
    : checkingMedia
      ? '正在检查媒体'
      : checklistPending
        ? '等待确认'
        : canStart
          ? '可以执行'
          : '待补充';
  const readinessMessage =
    startingTask || checkingMedia
      ? null
      : (alignmentError ??
        (needsOutputRoot
          ? '还需选择真实输出目录，完成后即可执行。'
          : hasInvalidInput
            ? '输入中存在无效路径，请先在清单中处理。'
            : inputs.length === 0
              ? null
              : hostStatus.state !== 'ready'
                ? `${HOST_STATUS_LABEL[hostStatus.state]}，暂时无法执行任务。`
                : null));
  const actionStatus =
    startingTask || checkingMedia || checklistPending
      ? checklistStatus
      : inputs.length === 0
        ? '尚未添加媒体'
        : canStart
          ? '媒体已检查 · 等待执行'
          : '媒体已检查';

  useLayoutEffect(() => {
    const panel = launchPanel.current;
    if (panel === null || typeof ResizeObserver === 'undefined') return;
    const update = () => preserveChecklistScrollbarSpace(panel);
    update();
    const size = new ResizeObserver(update);
    const text = new MutationObserver(update);
    size.observe(panel, { box: 'border-box' });
    text.observe(panel, { childList: true, characterData: true, subtree: true });
    text.observe(document.documentElement, { attributes: true, attributeFilter: ['style'] });
    return () => {
      size.disconnect();
      text.disconnect();
    };
  }, []);

  const requestStart = useCallback(() => {
    if (!canStart) return;
    if (needsPresetConfirmation) {
      setPresetConfirmationOpen(true);
      return;
    }
    void startTask();
  }, [canStart, needsPresetConfirmation, startTask]);

  useEffect(() => {
    const handleShortcut = (event: KeyboardEvent) => {
      if (
        activeView !== 'workspace' ||
        presetConfirmationOpen ||
        event.repeat ||
        !event.ctrlKey ||
        event.altKey ||
        event.metaKey ||
        event.shiftKey ||
        event.key !== 'Enter'
      ) {
        return;
      }
      event.preventDefault();
      requestStart();
    };
    window.addEventListener('keydown', handleShortcut);
    return () => window.removeEventListener('keydown', handleShortcut);
  }, [activeView, presetConfirmationOpen, requestStart]);

  const confirmPresetStart = useCallback(async () => {
    await startTask();
    setPresetConfirmationOpen(false);
  }, [startTask]);

  const closePresetConfirmation = useCallback(() => {
    if (!startingTask) setPresetConfirmationOpen(false);
  }, [startingTask]);

  const openProfileConfiguration = useCallback(() => {
    const panelSelector =
      profileMode === 'subtitle'
        ? '.subtitle-profile-panel'
        : '.preset-panel:not(.subtitle-profile-panel)';
    focusChecklistTarget(panelSelector, '.preset-card[aria-pressed="true"]');
  }, [profileMode]);

  const openInputMonitor = useCallback(() => {
    setTaskWorkspaceMode('monitor');
    setActiveView('tasks');
  }, [setActiveView, setTaskWorkspaceMode]);

  return (
    <section className="launch-card" aria-labelledby="launch-title">
      <div className="launch-unified" ref={launchPanel}>
        <div className="panel-heading launch-heading">
          <p className="step-label">PRE-FLIGHT</p>
          <div className="launch-heading-actions">
            {preparation?.canCancel ? (
              <button
                aria-label="取消转录准备"
                className="preflight-clear"
                disabled={preparation.cancelling}
                onClick={preparation.cancel}
                title="取消请求在模型加载结束后的安全边界处理"
                type="button"
              >
                <Trash2 size={14} /> 取消
              </button>
            ) : (
              (inputs.length > 0 || checkingMedia) && (
                <button
                  aria-label={
                    checkingMedia
                      ? '清除任务清单和正在检查的媒体'
                      : `清除任务清单中的 ${mediaCount} 个媒体文件`
                  }
                  className="preflight-clear"
                  onClick={clearInputs}
                  title="只清空当前任务清单，不删除本机媒体文件"
                  type="button"
                >
                  <Trash2 size={14} /> 清除
                </button>
              )
            )}
            <span className={`preflight-status ${canStart ? 'is-ready' : ''}`}>
              {canStart ? <CheckCircle2 size={14} /> : <AlertTriangle size={14} />}
              {checklistStatus}
            </span>
          </div>
          <h2 id="launch-title">
            {canStart
              ? '任务清单已就绪'
              : inputs.length > 0 || checkingMedia
                ? '任务清单'
                : '等待输入来源'}
          </h2>
        </div>
        <div aria-label="执行前清单" className="preflight-list">
          <CardButton
            aria-description={`${presetSummary}，${modelSummary}`}
            aria-label="前往版本与模型配置"
            className="preflight-item"
            onClick={openProfileConfiguration}
            type="button"
          >
            <span className="preflight-icon" aria-hidden="true">
              <Settings2 size={16} />
            </span>
            <div className="preflight-copy">
              <span className="preflight-key">版本与模型</span>
              <strong>{presetSummary}</strong>
              <small>
                <span className="preflight-multiline">{modelSummary}</span>
              </small>
            </div>
          </CardButton>

          <CardButton
            aria-description={`${mediaCount} 个媒体，${mediaSummary}`}
            aria-label="前往输入来源配置"
            className={`preflight-item ${inputs.length === 0 || hasInvalidInput ? 'needs-attention' : ''}`}
            onClick={() =>
              focusChecklistTarget('.source-panel', '.source-action-button.is-primary')
            }
            type="button"
          >
            <span className="preflight-icon" aria-hidden="true">
              <Files size={16} />
            </span>
            <div className="preflight-copy">
              <span className="preflight-key">媒体信息</span>
              <strong>{mediaCount} 个媒体</strong>
              <small>
                <span className="preflight-multiline">{mediaSummary}</span>
              </small>
            </div>
          </CardButton>

          <CardButton
            aria-description={`${outputSummary || '尚未选择输出格式'}，${outputLocationLabel}，${conflictPolicyLabel}`}
            aria-label="前往输出策略配置"
            className={`preflight-item ${needsOutputRoot || !hasOutputTarget ? 'needs-attention' : ''}`}
            onClick={() =>
              focusChecklistTarget(
                '.output-panel',
                '.output-location-options > button[aria-pressed="true"]',
              )
            }
            type="button"
          >
            <span className="preflight-icon" aria-hidden="true">
              <FolderOutput size={16} />
            </span>
            <div className="preflight-copy">
              <span className="preflight-key">输出策略</span>
              <strong>{outputSummary || '尚未选择输出格式'}</strong>
              <small>
                <span className="preflight-detail-lines preflight-output-details">
                  <span
                    className="preflight-multiline"
                    title={
                      output.rootDirectory !== null && usesCustomOutput
                        ? outputLocationLabel
                        : undefined
                    }
                  >
                    {outputLocationLabel}
                  </span>
                  <span className="preflight-conflict-policy">{conflictPolicyLabel}</span>
                </span>
              </small>
            </div>
          </CardButton>

          <CardButton
            aria-description={`${executionLabel}，${finishActionLabel}，${HOST_STATUS_LABEL[hostStatus.state]}`}
            aria-label="前往执行方式配置"
            className={`preflight-item ${hostStatus.state !== 'ready' ? 'needs-attention' : ''}`}
            onClick={() =>
              focusChecklistTarget(
                '.output-panel',
                '.finish-action-options > button[aria-pressed="true"]',
              )
            }
            type="button"
          >
            <span className="preflight-icon" aria-hidden="true">
              {hostStatus.state === 'ready' ? (
                <CheckCircle2 size={16} />
              ) : (
                <AlertTriangle size={16} />
              )}
            </span>
            <div className="preflight-copy">
              <span className="preflight-key">执行方式</span>
              <strong>{executionLabel}</strong>
              <small>
                <span className="preflight-detail-lines preflight-execution-details">
                  <span className="preflight-finish-action">{finishActionLabel}</span>
                  <span className="preflight-multiline">{HOST_STATUS_LABEL[hostStatus.state]}</span>
                </span>
              </small>
            </div>
          </CardButton>
        </div>

        <div className="launch-action-dock" role="group" aria-label="媒体进度与转录操作">
          <Button
            variant="primary"
            surface="flat"
            className="launch-submit"
            aria-describedby={readinessMessage ? 'launch-readiness' : undefined}
            disabled={!canStart}
            onClick={requestStart}
            type="button"
          >
            <span className="launch-submit-label">
              <span className="launch-submit-icon" aria-hidden="true">
                <Play fill="currentColor" size={15} />
              </span>
              <span>
                {startingTask
                  ? `${preparation.label}…`
                  : profileMode === 'subtitle'
                    ? `开始生成 ${outputSummary}`
                    : '开始本地转录'}
              </span>
            </span>
            <kbd aria-hidden="true" className="launch-shortcut">
              CTRL + ENTER
            </kbd>
          </Button>
          <div className="launch-action-footer">
            <p className="launch-summary">
              <span id="launch-readiness" role="status" aria-hidden={readinessMessage === null}>
                {readinessMessage}
              </span>
              {readinessMessage === null && actionStatus}
            </p>
            <button
              aria-label={`查看 ${mediaCount} 个媒体文件进度`}
              className="preflight-sources-link"
              disabled={inputs.length === 0}
              onClick={openInputMonitor}
              type="button"
            >
              <span>查看媒体进度</span>
              <ChevronRight aria-hidden="true" size={15} />
            </button>
          </div>
        </div>
      </div>
      <ConfirmDialog
        confirmLabel="继续转录"
        description={`当前选择“${preset.label}”，该版本未启用防幻觉优化，静音、噪声或长停顿片段可能产生重复或无效文本。`}
        onCancel={closePresetConfirmation}
        onConfirm={() => void confirmPresetStart()}
        open={presetConfirmationOpen}
        pending={startingTask}
        pendingLabel={`${preparation.label}…`}
        onPendingCancel={preparation.cancel}
        title="确认使用标准转录版本"
      >
        <dl>
          <div>
            <dt>当前工作区</dt>
            <dd>{profileMode === 'subtitle' ? outputSummary : 'TXT / Markdown 文本识别'}</dd>
          </div>
          <div>
            <dt>转录版本</dt>
            <dd>{preset.label}</dd>
          </div>
          <div>
            <dt>媒体数量</dt>
            <dd>{mediaCount} 个</dd>
          </div>
        </dl>
      </ConfirmDialog>
    </section>
  );
}

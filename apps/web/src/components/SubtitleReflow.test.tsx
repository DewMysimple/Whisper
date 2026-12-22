import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { desktopBridge } from '../bridge';
import { SUBTITLE_STYLES } from '../data/subtitleStyles.generated';
import { getSubtitlePreset, subtitleStyleFor } from '../data/subtitlePresets';
import { useWorkspace } from '../state/workspace';
import { SubtitleParameterEditor } from './ProfileParameterEditor';
import { SubtitleCacheSettings } from './SubtitleReflow';
import { TaskDetail } from './TaskDetail';

const store = useWorkspace.getState;
const source = 'C:\\media\\a.srt';
const target = 'C:\\media\\a.reflow.srt';

beforeEach(() => useWorkspace.setState({ ...useWorkspace.getInitialState() }));
afterEach(() => vi.restoreAllMocks());

it('derives all language-specific layouts from the catalog without resetting recognition parameters', async () => {
  for (const id of ['cn', 'cn2', 'en_v1', 'en_v2'] as const) {
    const lang = id.startsWith('cn') ? 'zh' : 'en';
    expect(getSubtitlePreset(id).subtitleParameters).toEqual(SUBTITLE_STYLES[0][lang]);
    for (const entry of SUBTITLE_STYLES) expect(subtitleStyleFor(id, entry[lang])).toBe(entry.id);
  }
  store().selectProfile('subtitle', 'cn2');
  store().setParameter('hotwords', '示例');
  const user = userEvent.setup();
  render(<SubtitleParameterEditor />);
  await user.click(screen.getByRole('button', { name: '课程' }));
  expect(store().subtitleParameters).toEqual(SUBTITLE_STYLES[2].zh);
  const input = screen.getByLabelText('每行最多字符');
  await user.clear(input);
  await user.type(input, '4');
  expect(screen.getByRole('alert')).toBeVisible();
  await user.tab();
  expect(input).toHaveValue(24);
  await user.click(screen.getByRole('button', { name: '恢复标准排版' }));
  expect(store().subtitleOverrides).toEqual({});
  expect(store().overrides.hotwords).toBe('示例');
});

it('reflows only completed outputs, leaves the original snapshot frozen and opens the returned file location', async () => {
  const task = {
    ...store().tasks[0]!,
    status: 'failed' as const,
    mediaStates: [
      {
        path: 'a.wav',
        status: 'completed' as const,
        progress: 100,
        stage: '',
        elapsedSeconds: 2,
        outputPaths: [source],
      },
      {
        path: 'b.wav',
        status: 'skipped' as const,
        progress: 100,
        stage: '',
        elapsedSeconds: 2,
        outputPaths: ['b.srt'],
      },
    ],
  };
  const original = structuredClone(task);
  useWorkspace.setState({ tasks: [task], selectedTaskId: task.id });
  store().setSubtitleParameter('max_characters_per_line', 33);
  const saved = store().subtitleParameters;
  let finish!: (value: { path: string }) => void;
  const reflow = vi.spyOn(desktopBridge, 'reflowSubtitle').mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  const open = vi.spyOn(desktopBridge, 'openOutputDirectory').mockResolvedValue(undefined);
  const user = userEvent.setup();
  render(<TaskDetail />);
  const panel = within(screen.getByRole('region', { name: '字幕重排' }));
  await user.click(panel.getByRole('button', { name: '影视' }));
  await user.click(panel.getByRole('button', { name: '重排并另存' }));
  expect(reflow).toHaveBeenCalledWith(source, SUBTITLE_STYLES[1].zh);
  expect(panel.getByRole('button', { name: '正在处理…' })).toBeDisabled();
  expect(panel.getByRole('button', { name: '自定义' })).toBeDisabled();
  await act(async () => finish({ path: target }));
  await user.click(panel.getByRole('button', { name: '打开目录' }));
  expect(open).toHaveBeenCalledWith(target);
  reflow.mockRejectedValueOnce({ message: '缓存已过期' });
  await user.click(panel.getByRole('button', { name: '自定义' }));
  await user.click(panel.getByRole('button', { name: '重排并另存' }));
  expect(reflow).toHaveBeenLastCalledWith(source, saved);
  expect(panel.getByRole('alert')).toHaveTextContent('缓存已过期');
  expect(store().tasks[0]).toEqual(original);
  expect(store().subtitleParameters).toBe(saved);
});

it('requires a ready worker and explicit cache confirmation, surfacing any host failure', async () => {
  const clear = vi
    .spyOn(desktopBridge, 'clearSubtitleCache')
    .mockRejectedValue(new Error('无法清理'));
  const user = userEvent.setup();
  const ready = store().hostStatus;
  useWorkspace.setState({ hostStatus: { ...ready, state: 'starting' } });
  render(<SubtitleCacheSettings />);
  const button = screen.getByRole('button', { name: '清理字幕缓存' });
  expect(button).toBeDisabled();
  act(() => useWorkspace.setState({ hostStatus: ready }));
  await user.click(button);
  await user.keyboard('{Escape}');
  expect(clear).not.toHaveBeenCalled();
  await user.click(button);
  await user.click(screen.getByRole('button', { name: '确认清理' }));
  expect(clear).toHaveBeenCalledTimes(1);
  expect(await screen.findByRole('alert')).toHaveTextContent('无法清理');
});

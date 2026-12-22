import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { workspaceStorageKey } from '../state/workspacePersistence';
import { ProjectGlossary } from './ProjectGlossary';

const storageKey = workspaceStorageKey + '.glossaries.v1';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.removeItem(storageKey);
});

it('keeps a broken library untouched and still allows one-time use', async () => {
  localStorage.setItem(storageKey, '{');
  const user = userEvent.setup();
  const apply = vi.fn();
  render(<ProjectGlossary current="Qwen" manualError={false} onApply={apply} />);
  await user.click(screen.getByText('项目术语表'));
  expect(screen.getByRole('alert')).toHaveTextContent('暂停保存');
  expect(screen.queryByLabelText('词表名称')).not.toBeInTheDocument();
  await user.type(screen.getByLabelText('词表内容'), 'qwen, Whisper');
  await user.click(screen.getByRole('button', { name: '导入当前提示' }));
  expect(screen.getByLabelText('词表内容')).toHaveValue('Qwen\nWhisper');
  expect(apply).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: '添加到术语提示' }));
  expect(apply).toHaveBeenCalledWith('Qwen\nWhisper');
  expect(localStorage.getItem(storageKey)).toBe('{');
});

it('preserves the original and the local edits on name conflict or failed save', async () => {
  const original = JSON.stringify([{ name: '课程', text: 'PyTorch' }]);
  localStorage.setItem(storageKey, original);
  const user = userEvent.setup();
  const apply = vi.fn();
  render(<ProjectGlossary current="" manualError={false} onApply={apply} />);
  await user.click(screen.getByText('项目术语表'));
  const name = screen.getByLabelText('词表名称');
  await user.type(name, '课程');
  await user.type(screen.getByLabelText('词表内容'), 'Python');
  const save = screen.getByRole('button', { name: '保存词表' });
  expect(save).toBeDisabled();
  expect(screen.getByRole('alert')).toHaveTextContent('名称已存在');
  await user.type(name, '二');
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new Error('full');
  });
  await user.click(save);
  expect(screen.getByRole('status')).toHaveTextContent('写入本机失败');
  expect(screen.getByLabelText('词表内容')).toHaveValue('Python');
  expect(localStorage.getItem(storageKey)).toBe(original);
  expect(apply).not.toHaveBeenCalled();
});

import { expect, test, type Page } from '@playwright/test';

const preview = 'whisper-subtitle.preview-state.v1';
const libraryKey = preview + '.glossaries.v1';

async function submit(page: Page) {
  await page.getByRole('button', { name: '转录工作台', exact: true }).click();
  await page.getByRole('button', { name: '选择媒体文件' }).click();
  await page.getByRole('button', { name: /开始本地转录/ }).click();
  await page.getByRole('button', { name: '继续转录', exact: true }).click();
  await expect(page.getByRole('heading', { name: '性能监控' })).toBeVisible();
}

test('reuses a local glossary across Qwen models and presets without injecting unselected terms', async ({
  page,
}, testInfo) => {
  await page.goto('/');
  const entry = page.getByRole('button', { name: '前往参数调节' });
  const summary = page.locator('.project-glossary > summary');
  const terms = page.getByLabel('词表内容');
  const hints = page.getByLabel('术语提示', { exact: true });
  const mode = page.getByRole('combobox', { name: '术语提示模式' });
  const apply = page.getByRole('button', { name: '添加到术语提示' });
  await entry.click();
  await expect(terms).toBeHidden();
  await summary.click();
  await expect(apply).toBeDisabled();
  await page.getByLabel('词表名称').fill('音频工程');
  await terms.fill('• PyTorch， 张老师 、PYTORCH ;\nVisual   Studio Code');
  await page.getByRole('button', { name: '整理去重' }).click();
  await expect(terms).toHaveValue('PyTorch\n张老师\nVisual Studio Code');
  await page.getByText('从文稿提取候选词').click();
  await page.getByLabel('待提取文稿').fill('这是私有文稿，讨论“梅尔滤波”和 Qwen3-ASR。');
  await page.getByRole('button', { name: '提取到词表' }).click();
  const text = 'PyTorch\n张老师\nVisual Studio Code\n梅尔滤波\nQwen3-ASR';
  await expect(terms).toHaveValue(text);
  await page.getByRole('button', { name: '保存词表' }).click();
  await expect(mode).toHaveText('不使用术语提示');
  expect(await page.evaluate((key) => JSON.parse(localStorage.getItem(key)!), libraryKey)).toEqual([
    { name: '音频工程', text },
  ]);
  expect(
    await page.evaluate(() =>
      localStorage.getItem('whisper-subtitle.desktop-state.v1.glossaries.v1'),
    ),
  ).toBeNull();
  await page.reload();
  await entry.click();
  const nav = page.getByLabel('模型与参数功能');
  await nav.getByRole('button', { name: /模型切换/ }).click();
  await page.getByRole('button', { name: '选择 Qwen3-ASR 0.6B 模型', exact: true }).click();
  await nav.getByRole('button', { name: /参数调节/ }).click();
  await page.getByRole('combobox', { name: '参数所属识别模式' }).click();
  await page.getByRole('option', { name: '中文转录' }).click();
  await mode.click();
  await page.getByRole('option', { name: '手动设置' }).click();
  await hints.fill('pytorch；陈老师');
  await hints.press('Tab');
  await summary.click();
  await page.getByRole('combobox', { name: '加载项目术语表' }).click();
  await page.getByRole('option', { name: '音频工程' }).click();
  await expect(terms).toHaveValue(text);
  await expect(hints).toHaveValue('pytorch；陈老师');
  await apply.click();
  await mode.click();
  await page.getByRole('option', { name: '手动设置' }).click();
  await expect(hints).toHaveValue(
    'pytorch；陈老师\n张老师\nVisual Studio Code\n梅尔滤波\nQwen3-ASR',
  );
  await expect(apply).toBeDisabled();
  const panel = page.locator('.project-glossary');
  await panel.screenshot({ path: testInfo.outputPath('glossary.png') });
  await page.setViewportSize({ width: 1080, height: 900 });
  await page.getByRole('button', { name: '切换为深色主题' }).click();
  await expect
    .poll(() => panel.evaluate((el) => el.scrollWidth - el.clientWidth))
    .toBeLessThanOrEqual(1);
  await panel.screenshot({ path: testInfo.outputPath('glossary-dark.png') });
  await hints.fill('人工校正\nPyTorch');
  await hints.press('Tab');
  await submit(page);
  await expect
    .poll(() =>
      page.evaluate((key) => {
        const state = JSON.parse(localStorage.getItem(key)!);
        return state.tasks.find(
          (task: { draft?: { overrides: { hotwords?: string } } }) =>
            task.draft?.overrides.hotwords === '人工校正\nPyTorch',
        )?.draft;
      }, preview),
    )
    .toMatchObject({
      modelId: 'qwen3-asr-0.6b',
      basePresetId: 'cn',
      overrides: { hotwords: '人工校正\nPyTorch' },
    });
  expect(await page.evaluate((key) => localStorage.getItem(key), preview)).not.toMatch(
    /私有文稿|音频工程|梅尔滤波/,
  );
});

test('rejects overflow and leaves a disabled hint out of new task overrides after deleting the glossary', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: '前往参数调节' }).click();
  await page.locator('.project-glossary > summary').click();
  const terms = page.getByLabel('词表内容');
  const apply = page.getByRole('button', { name: '添加到术语提示' });
  const hints = page.getByLabel('术语提示', { exact: true });
  await page.getByLabel('词表名称').fill('第二项目');
  await terms.fill('A'.repeat(4001));
  await expect(page.getByRole('alert')).toContainText('超过 4000');
  await expect(page.getByRole('button', { name: '保存词表' })).toBeDisabled();
  await expect(apply).toBeDisabled();
  await terms.fill('Qwen');
  await page.getByRole('button', { name: '保存词表' }).click();
  await apply.click();
  await expect(hints).toHaveValue('Qwen');
  await hints.fill('X'.repeat(4001));
  await hints.press('Tab');
  await expect(page.getByRole('alert')).toContainText('尚未应用');
  await expect(apply).toBeDisabled();
  await hints.fill('X'.repeat(4000));
  await hints.press('Tab');
  await expect(page.getByRole('alert')).toContainText('合并后超过 4000');
  await expect(apply).toBeDisabled();
  await page.getByRole('button', { name: '删除词表' }).click();
  await page.getByRole('button', { name: '确认删除词表' }).click();
  await expect(hints).toHaveValue('X'.repeat(4000));
  expect(await page.evaluate((key) => localStorage.getItem(key), libraryKey)).toBe('[]');
  await page.getByRole('combobox', { name: '术语提示模式' }).click();
  await page.getByRole('option', { name: '不使用术语提示' }).click();
  await terms.fill('不应注入');
  await submit(page);
  await expect
    .poll(() =>
      page.evaluate((key) => {
        const tasks = JSON.parse(localStorage.getItem(key) ?? '{}').tasks;
        return tasks?.length === 3 ? tasks[0]?.draft : undefined;
      }, preview),
    )
    .toMatchObject({ basePresetId: 'en_v1', effectiveParameters: { hotwords: null } });
  expect(
    await page.evaluate(
      (key) => JSON.parse(localStorage.getItem(key)!).tasks[0].draft.overrides,
      preview,
    ),
  ).toEqual({});
});

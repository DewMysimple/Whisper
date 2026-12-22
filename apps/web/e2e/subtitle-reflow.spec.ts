import { expect, test } from '@playwright/test';

test('keeps style controls inside the minimum desktop width in both themes', async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1080, height: 900 });
  await page.goto('/');
  const panel = page.getByRole('region', { name: 'SRT 字幕识别与参数' });
  await panel.getByRole('button', { name: /英文防幻觉/ }).click();
  for (const [name, next] of [
    ['light', '切换为深色主题'],
    ['dark', '切换为浅色主题'],
  ] as const) {
    await panel.getByRole('button', { name: '课程', exact: true }).click();
    for (const element of [
      panel,
      panel.getByRole('group', { name: '字幕风格' }),
      page.locator('.subtitle-parameter-grid'),
    ]) {
      expect(
        await element.evaluate((node) => node.scrollWidth - node.clientWidth),
      ).toBeLessThanOrEqual(1);
    }
    await panel.screenshot({
      path: info.outputPath('subtitle-' + name + '.png'),
      animations: 'disabled',
    });
    await page.getByRole('button', { name: next }).click();
  }
});

test('updates all six SRT settings, retains user edits and saves a copy for each historical file', async ({
  page,
}, info) => {
  await page.goto('/');
  const panel = page.getByRole('region', { name: 'SRT 字幕识别与参数' });
  await panel.getByRole('button', { name: /中文防幻觉/ }).click();
  const styles = panel.getByRole('group', { name: '字幕风格' });
  const width = panel.getByRole('spinbutton', { name: '每行最多字符' });
  await expect(styles.getByRole('button')).toHaveCount(5);
  await styles.getByRole('button', { name: '影视' }).click();
  await expect(width).toHaveValue('20');
  await panel.getByRole('button', { name: /英文转录/ }).click();
  await expect(width).toHaveValue('40');
  await styles.getByRole('button', { name: '课程' }).click();
  await expect(panel.getByText(/每行 48 字符/)).toContainText('最多 2 行');
  await styles.getByRole('button', { name: '短视频' }).click();
  await expect(width).toHaveValue('24');
  await width.fill('31');
  await width.press('Tab');
  await expect(styles.getByRole('button', { name: '自定义' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await styles.getByRole('button', { name: '标准' }).click();
  await expect(width).toHaveValue('42');
  await styles.getByRole('button', { name: '自定义' }).click();
  await expect(width).toHaveValue('31');
  await panel.screenshot({ path: info.outputPath('subtitle-style.png') });
  const key = 'whisper-subtitle.preview-state.v1';
  await expect
    .poll(() =>
      page.evaluate(
        (k) => JSON.parse(localStorage.getItem(k) ?? '{}').preferences?.subtitleParameters,
        key,
      ),
    )
    .toEqual({
      max_characters_per_line: 31,
      max_lines_per_cue: 1,
      min_cue_duration_ms: 600,
      max_cue_duration_ms: 3000,
      max_characters_per_second: 22,
      cue_gap_ms: 50,
    });
  await page.evaluate((k) => {
    const data = JSON.parse(localStorage.getItem(k)!);
    data.tasks = [
      {
        ...data.tasks[0],
        id: 'mock-reflow',
        title: 'subtitle.wav',
        status: 'completed',
        presetId: 'cn2',
        draft: undefined,
        outputs: ['C:\\Media\\first.srt', 'C:\\Media\\second.SRT', 'C:\\Media\\first.txt'],
      },
    ];
    localStorage.setItem(k, JSON.stringify(data));
  }, key);
  await page.reload();
  await expect(width).toHaveValue('31');
  const history = async () => {
    await page
      .getByRole('navigation', { name: '主导航' })
      .getByRole('button', { name: /任务监控与记录/ })
      .click();
    await page
      .getByLabel('任务监控与历史记录')
      .getByRole('button', { name: /历史记录/ })
      .click();
    await page.getByRole('button', { name: '查看 subtitle.wav 详情' }).first().click();
  };
  await history();
  const detail = page.getByRole('region', { name: '字幕重排' });
  const apply = detail.getByRole('button', { name: '重排并另存' });
  await expect(apply).toHaveCount(2);
  await detail.getByRole('button', { name: '课程' }).click();
  await expect(detail).toContainText('每行 24 字符');
  await apply.first().click();
  await expect(detail.getByRole('status')).toContainText('first.reflow.srt');
  await detail.getByRole('button', { name: '打开目录' }).click();
  await detail.getByRole('button', { name: '自定义' }).click();
  await expect(detail).toContainText('每行 31 字符');
  await apply.last().click();
  await expect(detail.getByRole('status').last()).toContainText('second.reflow.srt');
  await apply.first().click();
  await expect(detail).toContainText('first.reflow-2.srt');
  await detail.screenshot({ path: info.outputPath('reflow-results.png') });
  await page.getByRole('button', { name: '关闭任务详情' }).click();
  await page.getByRole('button', { name: '偏好设置', exact: true }).click();
  const settings = page.getByRole('region', { name: '本机字幕缓存' });
  await expect(settings).toContainText('有效期 7 天');
  await settings.getByRole('button', { name: '清理字幕缓存' }).click();
  await page.getByRole('button', { name: '取消', exact: true }).click();
  await expect(settings.getByRole('status')).toHaveCount(0);
  await settings.getByRole('button', { name: '清理字幕缓存' }).click();
  await page.getByRole('button', { name: '确认清理', exact: true }).click();
  await expect(settings.getByRole('status')).toContainText('已清理 2 条字幕缓存');
  await history();
  await apply.first().click();
  await expect(detail.getByRole('alert')).toContainText('找不到对应的逐词缓存');
});

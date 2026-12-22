import { expect, test } from '@playwright/test';

test('Qwen settings are isolated across the two installed models', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveTitle('Whisper');
  await page.getByRole('button', { name: '前往参数调节' }).click();
  const navigation = page.getByLabel('模型与参数功能');
  const language = page.getByRole('combobox', { name: '识别语言', exact: true });
  await language.click();
  await page.getByRole('option', { name: /· ja$/ }).click();
  await expect(language).toContainText('ja');
  await navigation.getByRole('button', { name: /模型切换/ }).click();
  await page.getByRole('button', { name: '选择 Qwen3-ASR 0.6B 模型', exact: true }).click();
  await navigation.getByRole('button', { name: /参数调节/ }).click();
  await expect(language).toHaveText('自动检测');
  await expect(page.getByLabel('束搜索宽度', { exact: true })).toHaveCount(0);
  await expect(page.getByLabel('温度与回退序列', { exact: true })).toHaveCount(0);
  await expect(page.locator('.config-field')).toHaveCount(14);
  await page.getByRole('combobox', { name: '术语提示模式' }).click();
  await page.getByRole('option', { name: '手动设置' }).click();
  await page.getByLabel('术语提示', { exact: true }).fill('本地术语');
  await page.getByLabel('术语提示', { exact: true }).press('Tab');
  await page.getByRole('button', { name: /硬件优化/ }).click();
  await expect(page.locator('.optimization-schemes > button')).toHaveCount(3);
  await page.getByRole('button', { name: /模型与参数/ }).click();
  await navigation.getByRole('button', { name: /模型切换/ }).click();
  await page.getByRole('button', { name: '选择 Qwen3-ASR 1.7B 模型', exact: true }).click();
  await navigation.getByRole('button', { name: /参数调节/ }).click();
  await expect(language).toContainText('ja');
  await expect(page.getByRole('combobox', { name: '术语提示模式' })).toHaveText('不使用术语提示');
});

test('switches recognition profiles, explains alignment and freezes an SRT task', async ({
  page,
}, testInfo) => {
  await page.goto('/');
  const entry = page.getByRole('button', { name: '前往参数调节' });
  const workspace = page.getByRole('button', { name: '转录工作台', exact: true });
  const profiles = page.getByRole('radiogroup', { name: '识别策略' });
  const standard = profiles.getByRole('radio', { name: '标准' });
  const smart = profiles.getByRole('radio', { name: '智能场景' });
  const precision = profiles.getByRole('radio', { name: '极致精度' });
  const timestamps = page.getByRole('checkbox', { name: '词级时间戳' });
  await entry.click();
  await expect(standard).toBeChecked();
  await smart.check();
  await expect(profiles).toHaveAccessibleDescription(/当前仅常规识别/);
  await timestamps.check();
  await expect(profiles).not.toHaveAccessibleDescription(/当前仅常规识别/);
  await smart.press('ArrowRight');
  await expect(precision).toBeChecked();
  await page.getByRole('button', { name: '恢复识别策略默认值' }).click();
  await expect(standard).toBeChecked();
  await expect(timestamps).toBeChecked();
  await timestamps.uncheck();
  await precision.check();
  const preset = page.getByRole('combobox', { name: '参数所属识别模式' });
  await preset.click();
  await page.getByRole('option', { name: '中文转录' }).click();
  await expect(standard).toBeChecked();
  await preset.click();
  await page.getByRole('option', { name: '英文转录' }).click();
  await expect(precision).toBeChecked();
  await workspace.click();
  await page
    .getByRole('region', { name: 'SRT 字幕识别与参数' })
    .getByRole('button', { name: /英文转录/ })
    .click();
  await entry.click();
  await expect(precision).toBeChecked();
  await expect(timestamps).toBeChecked();
  await expect(timestamps).toBeDisabled();
  await expect(profiles).not.toHaveAccessibleDescription(/当前仅常规识别/);
  await profiles.screenshot({ path: testInfo.outputPath('recognition-profiles.png') });
  await page.reload();
  await entry.click();
  await expect(precision).toBeChecked();
  await workspace.click();
  await page.getByRole('button', { name: '选择媒体文件' }).click();
  await page.getByRole('button', { name: /开始生成 SRT/ }).click();
  await page.getByRole('button', { name: '继续转录', exact: true }).click();
  await expect
    .poll(() =>
      page.evaluate(() => {
        const state = JSON.parse(localStorage.getItem('whisper-subtitle.preview-state.v1')!);
        return state.tasks[0]?.draft;
      }),
    )
    .toMatchObject({
      recognitionStrategy: 'stable_primary',
      overrides: { recognition_profile: 'precision' },
      effectiveParameters: { recognition_profile: 'precision', word_timestamps: true },
    });
});

test('configures models and parameters through the shared entry, persists them and freezes a task', async ({
  page,
}) => {
  await page.goto('/');
  const entry = page.getByRole('button', { name: '前往参数调节' });
  await expect(entry).toHaveClass(/workspace-entry-card/);
  await expect(page.getByRole('button', { name: '粘贴 Windows 路径' })).toHaveClass(
    /workspace-entry-card/,
  );
  await entry.click();
  await expect(page.getByRole('heading', { name: '识别与对齐' })).toBeVisible();
  await page.getByRole('combobox', { name: '参数所属识别模式' }).click();
  await page.getByRole('option', { name: '中文防幻觉' }).click();
  await page.getByLabel('识别窗口长度（秒）', { exact: true }).fill('7');
  await page.getByLabel('识别窗口长度（秒）', { exact: true }).press('Tab');
  await page.getByLabel('语音起点阈值', { exact: true }).fill('0.65');
  await page.getByLabel('语音起点阈值', { exact: true }).press('Tab');
  await page.getByRole('combobox', { name: '初始提示词模式' }).click();
  await page.getByRole('option', { name: '手动设置' }).click();
  await page.getByLabel('初始提示词', { exact: true }).fill('Whisper\n中文术语');
  await page.getByLabel('初始提示词', { exact: true }).press('Tab');
  await page.getByRole('combobox', { name: '每窗口最大新 token 数模式' }).click();
  await page.getByRole('option', { name: '模型默认上限' }).click();
  await page.getByLabel('识别窗口长度（秒）', { exact: true }).fill('0');
  await page.getByLabel('识别窗口长度（秒）', { exact: true }).press('Tab');
  await expect(page.getByRole('alert')).toContainText('尚未应用');
  await page.getByLabel('识别窗口长度（秒）', { exact: true }).fill('7');
  await page.getByLabel('识别窗口长度（秒）', { exact: true }).press('Tab');
  await expect(page.getByRole('alert')).toHaveCount(0);
  await page
    .getByLabel('模型与参数功能')
    .getByRole('button', { name: /模型切换/ })
    .click();
  await page.getByRole('button', { name: '选择 Qwen3-ASR 0.6B 模型' }).click();
  await page
    .getByLabel('模型与参数功能')
    .getByRole('button', { name: /参数调节/ })
    .click();
  await expect(page.getByLabel('识别窗口长度（秒）', { exact: true })).toHaveValue('30');
  await page
    .getByLabel('模型与参数功能')
    .getByRole('button', { name: /模型切换/ })
    .click();
  await page.getByRole('button', { name: '选择 Qwen3-ASR 1.7B 模型' }).click();
  await page
    .getByLabel('模型与参数功能')
    .getByRole('button', { name: /参数调节/ })
    .click();
  await expect(page.getByLabel('识别窗口长度（秒）', { exact: true })).toHaveValue('7');
  await page.reload();
  await page.getByRole('button', { name: '前往参数调节' }).click();
  await expect(page.getByLabel('初始提示词', { exact: true })).toHaveValue('Whisper\n中文术语');
  await expect(page.getByRole('combobox', { name: '每窗口最大新 token 数模式' })).toHaveText(
    '模型默认上限',
  );
  await page.getByRole('button', { name: '转录工作台', exact: true }).click();
  await page.getByRole('button', { name: '选择媒体文件' }).click();
  await page.getByRole('button', { name: /开始本地转录/ }).click();
  await expect
    .poll(() =>
      page.evaluate(() => {
        const state = JSON.parse(localStorage.getItem('whisper-subtitle.preview-state.v1')!);
        return state.tasks.find(
          (task: { draft?: { overrides: { chunk_length?: number } } }) =>
            task.draft?.overrides.chunk_length === 7,
        )?.draft;
      }),
    )
    .toMatchObject({
      modelId: 'qwen3-asr-1.7b',
      overrides: {
        chunk_length: 7,
        vad_threshold: 0.65,
        initial_prompt: 'Whisper\n中文术语',
        max_new_tokens: null,
      },
    });
  expect(
    await page.evaluate(() => localStorage.getItem('whisper-subtitle.desktop-state.v1')),
  ).toBeNull();
});

test('model cards keep a stable hover surface and offer a separate directory action without exposing paths', async ({
  page,
}, testInfo) => {
  await page.goto('/');
  await page.getByRole('button', { name: /模型与参数/ }).click();
  const cards = page.locator('.config-model');
  await expect(cards).toHaveCount(2);
  await expect(page.locator('.config-model code')).toHaveCount(0);
  await expect(page.locator('.config-model-grid')).not.toContainText('models\\');
  await expect(page.locator('.config-model-choice.card-button')).toHaveCount(2);
  const selected = page.getByRole('button', { name: '选择 Qwen3-ASR 1.7B 模型' });
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: '打开 Qwen3-ASR 0.6B 模型目录' }).click();
  await expect(page.getByRole('status')).toContainText('桌面开发版');
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  const lighter = page.getByRole('button', { name: '选择 Qwen3-ASR 0.6B 模型' });
  const before = await lighter.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    return { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
  });
  await lighter.hover();
  await page.waitForTimeout(200);
  const after = await lighter.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return {
      box: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
      shadow: style.boxShadow,
      transform: style.transform,
      hovered: element.matches(':hover'),
    };
  });
  expect(after.box).toEqual(before);
  expect(after.shadow).toBe('none');
  expect(after.transform).toBe('none');
  expect(after.hovered).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('model-cards-light.png') });
  await page.getByRole('button', { name: '切换为深色主题' }).click();
  await page.waitForTimeout(350);
  await page.screenshot({ path: testInfo.outputPath('model-cards-dark.png') });
});

test('configuration renders in both themes and preserves accessible editable fields at narrow widths', async ({
  page,
}, testInfo) => {
  await page.goto('/');
  await page.getByRole('button', { name: '前往参数调节' }).click();
  for (const theme of ['light', 'dark']) {
    const toggle = page.getByRole('button', {
      name: theme === 'dark' ? '切换为深色主题' : '切换为浅色主题',
    });
    if (await toggle.count()) await toggle.click();
    for (const width of [1728, 1080, 760]) {
      await page.setViewportSize({ width, height: 1000 });
      if (width === 1728) {
        await page.getByRole('combobox', { name: '识别语言', exact: true }).click();
        const taskChoice = page.getByRole('option', { name: '自动检测' });
        await expect(taskChoice).toBeVisible();
        expect(
          await taskChoice.evaluate((element) => {
            const box = element.getBoundingClientRect();
            return element.contains(
              document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2),
            );
          }),
        ).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`configuration-menu-${theme}.png`) });
        await page.getByRole('combobox', { name: '识别语言', exact: true }).press('Escape');
      }
      expect(
        await page.locator('.configuration-view').evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      await page.getByLabel('识别窗口长度（秒）', { exact: true }).focus();
      await expect(page.getByLabel('识别窗口长度（秒）', { exact: true })).toBeFocused();
      await page
        .getByLabel('模型与参数功能')
        .getByRole('button', { name: /模型切换/ })
        .click();
      const cards = page.locator('.config-model');
      await expect(cards).toHaveCount(2);
      const geometry = await cards.evaluateAll((elements) =>
        elements.map((element) => {
          const bounds = element.getBoundingClientRect();
          return {
            width: bounds.width,
            height: bounds.height,
            top: Math.round(bounds.top),
            overflow: element.scrollWidth - element.clientWidth,
          };
        }),
      );
      expect(
        Math.max(...geometry.map((item) => item.width)) -
          Math.min(...geometry.map((item) => item.width)),
      ).toBeLessThanOrEqual(1);
      expect(
        Math.max(...geometry.map((item) => item.height)) -
          Math.min(...geometry.map((item) => item.height)),
      ).toBeLessThanOrEqual(1);
      expect(geometry.every((item) => item.overflow <= 1)).toBe(true);
      // The desktop shell keeps its 1080px minimum width even in a narrower viewport.
      expect(new Set(geometry.map((item) => item.top)).size).toBe(1);
      expect(
        await page.locator('.configuration-view').evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      await page
        .getByLabel('模型与参数功能')
        .getByRole('button', { name: /参数调节/ })
        .click();
    }
    // Exercise the container breakpoint independently of the desktop shell's minimum width.
    await page.locator('.configuration-view').evaluate((element) => {
      (element as HTMLElement).style.width = '540px';
    });
    await page
      .getByLabel('模型与参数功能')
      .getByRole('button', { name: /模型切换/ })
      .click();
    const narrowGeometry = await page.locator('.config-model').evaluateAll((elements) =>
      elements.map((element) => {
        const bounds = element.getBoundingClientRect();
        return { width: bounds.width, height: bounds.height, left: bounds.left, top: bounds.top };
      }),
    );
    expect(new Set(narrowGeometry.map((item) => item.top)).size).toBe(2);
    expect(new Set(narrowGeometry.map((item) => item.left)).size).toBe(1);
    expect(new Set(narrowGeometry.map((item) => item.width)).size).toBe(1);
    expect(new Set(narrowGeometry.map((item) => item.height)).size).toBe(1);
    await page
      .getByLabel('模型与参数功能')
      .getByRole('button', { name: /参数调节/ })
      .click();
    expect(
      await page.locator('.configuration-view').evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
    await page.locator('.configuration-view').evaluate((element) => {
      (element as HTMLElement).style.removeProperty('width');
    });
  }
  await page.getByRole('button', { name: '转录工作台', exact: true }).click();
  await page.getByRole('button', { name: /任务监控与记录/ }).click();
  await page
    .getByLabel('任务监控与历史记录')
    .getByRole('button', { name: /历史记录/ })
    .click();
  await expect(page.locator('.task-card-created svg')).toHaveCount(0);
});

test('configuration shares the monitor navigation and performance panel presentation', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: /任务监控与记录/ }).click();
  const monitorNavigation = await page.locator('.task-workspace-switcher').evaluate((element) => {
    const style = getComputedStyle(element);
    return { background: style.backgroundColor, border: style.borderBottom, gap: style.gap };
  });
  await page.getByRole('button', { name: /性能监控/ }).click();
  const performancePanel = await page.locator('.performance-trend').evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      background: style.backgroundColor,
      border: style.border,
      radius: style.borderRadius,
      shadow: style.boxShadow,
    };
  });
  await page.getByRole('button', { name: /模型与参数/ }).click();
  const navigation = page.getByLabel('模型与参数功能');
  await expect(navigation.locator('.segmented-card')).toHaveCount(2);
  expect(
    await navigation.evaluate((element) => {
      const style = getComputedStyle(element);
      return { background: style.backgroundColor, border: style.borderBottom, gap: style.gap };
    }),
  ).toEqual(monitorNavigation);
  expect(
    await page.locator('.config-workbench').evaluate((element) => {
      const style = getComputedStyle(element);
      return {
        background: style.backgroundColor,
        border: style.border,
        radius: style.borderRadius,
        shadow: style.boxShadow,
      };
    }),
  ).toEqual(performancePanel);
  await navigation.getByRole('button', { name: /参数调节/ }).click();
  await expect(navigation.getByRole('button', { name: /参数调节/ })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await expect(page.locator('.config-field')).toHaveCount(14);
});

test('switching model and parameter pages preserves horizontal alignment and rounded panel corners', async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 2248, height: 900 });
  await page.goto('/');
  await page.getByRole('button', { name: /模型与参数/ }).click();
  const navigation = page.getByLabel('模型与参数功能');
  const workbench = page.locator('.config-workbench');
  await expect(workbench.locator('.config-context')).toHaveCount(0);
  const modelLeft = await workbench.evaluate((element) => element.getBoundingClientRect().left);
  await navigation.getByRole('button', { name: /参数调节/ }).click();
  await expect(page.locator('.config-section')).toHaveCount(3);
  const parameterLeft = await workbench.evaluate((element) => element.getBoundingClientRect().left);
  expect(parameterLeft).toBeCloseTo(modelLeft, 1);
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollHeight > window.innerHeight))
    .toBe(true);
  await expect(page.locator('.config-section').first()).toHaveCSS('overflow', 'hidden');
  await page.screenshot({ path: testInfo.outputPath('parameter-panel-corners.png') });
  await page.getByRole('combobox', { name: '识别语言', exact: true }).click();
  await expect(page.locator('.config-section').first()).toHaveCSS('overflow', 'visible');
  await expect(page.getByRole('option', { name: '自动检测' })).toBeVisible();
  await page.getByRole('combobox', { name: '识别语言', exact: true }).press('Escape');
  const lastMode = page.getByRole('combobox', { name: '每窗口最大新 token 数模式' });
  await lastMode.click();
  await expect(page.locator('.config-section').first()).toHaveCSS('overflow', 'visible');
  const defaultLimit = page.getByRole('option', { name: '模型默认上限' });
  await expect(defaultLimit).toBeVisible();
  expect(
    await defaultLimit.evaluate((element) => {
      const box = element.getBoundingClientRect();
      return element.contains(
        document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2),
      );
    }),
  ).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('parameter-bottom-menu.png') });
  await lastMode.press('Escape');
  await navigation.getByRole('button', { name: /模型切换/ }).click();
  expect(await workbench.evaluate((element) => element.getBoundingClientRect().left)).toBeCloseTo(
    modelLeft,
    1,
  );
  await navigation.getByRole('button', { name: /参数调节/ }).click();
  const configuration = page.locator('.configuration-view');
  const lastField = page.locator('.config-section').first().locator('.config-field').last();
  for (const width of [850, 540]) {
    await configuration.evaluate((element, nextWidth) => {
      (element as HTMLElement).style.width = `${nextWidth}px`;
    }, width);
    const profiles = page.getByRole('radiogroup', { name: '识别策略' });
    expect(await profiles.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const corners = await lastField.evaluate((element) => {
      const style = getComputedStyle(element);
      return [parseFloat(style.borderBottomLeftRadius), parseFloat(style.borderBottomRightRadius)];
    });
    expect(corners[1]).toBeGreaterThan(0);
    expect(corners[0] > 0).toBe(width === 540);
  }
});

test('legacy desktop history remains readable and cannot resubmit retired models', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: '切换为深色主题' }).click();
  const key = 'whisper-subtitle.preview-state.v1';
  await expect.poll(() => page.evaluate((key) => localStorage.getItem(key), key)).not.toBeNull();
  await page.evaluate((key) => {
    const original = JSON.parse(localStorage.getItem(key)!);
    const modelId = 'large-v3-turbo';
    const overrides = { beam_size: 9 };
    const parameters = { ...original.preferences.parameters, ...overrides };
    original.preferences = {
      ...original.preferences,
      modelId,
      selectedModelId: modelId,
      overrides,
      parameters,
      parameterProfiles: { [`${modelId}:cn`]: overrides },
      executionOptions: { device: 'cpu', compute_type: 'int8' },
    };
    const source = original.tasks[0];
    original.tasks = [
      {
        ...source,
        title: 'legacy.wav',
        status: 'completed',
        modelId,
        draft: { ...source.draft, modelId, overrides, effectiveParameters: parameters },
      },
    ];
    localStorage.setItem(key, JSON.stringify(original));
  }, key);
  await page.reload();
  await expect(page.getByText(/旧模型已下线/).first()).toBeVisible();
  await expect(page.getByText(/Qwen3-ASR 1.7B · 本地离线处理/).first()).toBeVisible();
  await page.getByRole('button', { name: /任务监控与记录/ }).click();
  await page
    .getByLabel('任务监控与历史记录')
    .getByRole('button', { name: /历史记录/ })
    .click();
  await expect(page.getByRole('button', { name: /重新转录 legacy/ })).toHaveCount(0);
  await page
    .getByRole('group', { name: 'legacy.wav 的操作' })
    .getByRole('button', { name: '查看 legacy.wav 详情' })
    .click();
  const details = page.getByRole('dialog');
  await expect(details).toContainText('large-v3-turbo（已下线）');
  await expect(details).toContainText('beam_size');
  await expect(details).toContainText('此配置仅供查阅');
  await expect(details.getByRole('button', { name: /载入原配置|继续转录/ })).toHaveCount(0);
});

test('language picker follows the active word alignment capabilities and stays keyboard accessible', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: '前往参数调节' }).click();
  const picker = page.getByRole('combobox', { name: '识别语言', exact: true });
  await picker.click();
  await expect(page.getByRole('option', { name: /· ar/ })).toBeEnabled();
  await picker.press('End');
  await expect(page.getByRole('option', { name: /· ro/ })).toBeInViewport();
  await picker.press('Escape');
  await page.getByRole('checkbox', { name: '词级时间戳' }).check();
  await picker.click();
  await expect(page.getByRole('option', { name: /· ar/ })).toBeDisabled();
  await expect(page.getByRole('option', { name: /· ja/ })).toBeEnabled();
});

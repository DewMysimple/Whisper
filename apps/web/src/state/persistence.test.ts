import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { TaskSnapshot } from '../contracts/desktop';
import { hasReusableDraft, canResumeTask } from './workspaceTaskState';
import { getPreset } from '../data/presets';
import { getSubtitlePreset } from '../data/subtitlePresets';
import {
  exportPreferences,
  importPreferences,
  loadWorkspaceState,
  saveWorkspaceState,
  type WorkspacePreferences,
} from './persistence';

const preferences: WorkspacePreferences = {
  executionOptions: {},
  theme: 'dark',
  accentPreset: 'blue',
  customAccentColor: '#1A73E8',
  uiFontSize: 15,
  workspaceFontSize: 16,
  logFontSize: 13,
  uiFontFamily: 'microsoft-yahei-ui',
  monoFontFamily: 'consolas',
  sidebarWidth: 320,
  workspaceWidth: 1600,
  topbarHeight: 132,
  topbarCollapsed: false,
  selectedModelId: 'qwen3-asr-1.7b',
  selectedPresetId: 'en_v1',
  profileMode: 'transcript',
  recognitionStrategy: 'stable_primary',
  parameters: { ...getPreset('en_v1').parameters },
  overrides: {},
  parameterProfiles: {},
  subtitleParameters: { ...getSubtitlePreset('en_v1').subtitleParameters },
  subtitleOverrides: {},
  output: {
    mode: 'source',
    rootDirectory: null,
    txtEnabled: true,
    markdownEnabled: false,
    srtEnabled: false,
    preserveSourceTxt: false,
    preserveSourceMarkdown: false,
    conflictPolicy: 'confirm_overwrite',
  },
};

const runningTask: TaskSnapshot = {
  id: 'task-persisted',
  title: 'persisted.wav',
  sourceCount: 1,
  presetId: 'en_v1',
  modelId: 'qwen3-asr-1.7b',
  isCustom: false,
  status: 'running',
  progress: 50,
  stage: 'GPU 转录中',
  elapsed: '00:10',
  createdAt: '10:00',
};

describe('desktop workspace persistence', () => {
  beforeEach(() => localStorage.clear());

  it.each(['source', 'folders', 'custom'] as const)('persists the %s output strategy', (mode) => {
    const selected = {
      ...preferences,
      output: {
        ...preferences.output,
        mode,
        rootDirectory: mode === 'custom' ? 'D:\\课程输出' : null,
      },
    };
    expect(importPreferences(exportPreferences(selected)).output).toEqual(selected.output);
  });

  it('migrates legacy preferences to format folders and removes additional copies', () => {
    const legacy = {
      ...preferences,
      output: {
        ...preferences.output,
        mode: 'compatibility' as const,
        preserveSourceTxt: true,
        preserveSourceMarkdown: true,
      },
    };
    expect(importPreferences(exportPreferences(legacy)).output).toMatchObject({
      mode: 'folders',
      preserveSourceTxt: false,
      preserveSourceMarkdown: false,
    });
  });

  it('restores preferences and marks active work as interrupted', () => {
    saveWorkspaceState(preferences, [runningTask]);
    const restored = loadWorkspaceState();
    expect(restored?.preferences.theme).toBe('dark');
    expect(restored?.preferences).toEqual(expect.objectContaining(preferences));
    expect(restored?.tasks[0]).toEqual(
      expect.objectContaining({ status: 'failed', errorCode: 'host.session_interrupted' }),
    );
  });

  it('recovers preferences and valid history around a corrupt fiftieth record', () => {
    const tasks: unknown[] = Array.from({ length: 100 }, (_, i) => ({
      ...runningTask,
      id: `${i}`,
    }));
    tasks[49] = { id: 'broken' };
    const raw = JSON.stringify({ schemaVersion: 1, preferences, tasks });
    localStorage.setItem('recovery-test', raw);
    const restored = loadWorkspaceState('recovery-test');
    expect(restored?.preferences).toEqual(preferences);
    expect(restored?.tasks).toHaveLength(99);
    expect(restored?.tasks.at(-1)?.id).toBe('99');
    expect(localStorage.getItem('recovery-test.recovery-backup')).toBe(raw);
  });

  it('isolates a malformed optional draft and enforces the valid history limit', () => {
    const tasks = Array.from({ length: 110 }, (_, i) => ({ ...runningTask, id: `${i}` }));
    localStorage.setItem(
      'recovery-test',
      JSON.stringify({
        schemaVersion: 1,
        preferences,
        tasks: [{ ...runningTask, draft: {} }, ...tasks],
      }),
    );
    expect(loadWorkspaceState('recovery-test')?.tasks).toHaveLength(100);
    expect(loadWorkspaceState('recovery-test')?.tasks[0]?.id).toBe('0');
  });

  it.each(['{broken', '{"schemaVersion":2}'])('preserves unreadable state %s', (raw) => {
    localStorage.setItem('recovery-test', raw);
    expect(loadWorkspaceState('recovery-test')).toBeNull();
    expect(localStorage.getItem('recovery-test.recovery-backup')).toBe(raw);
  });

  it('recovers valid preferences when the history container is corrupt', () => {
    localStorage.setItem(
      'recovery-test',
      JSON.stringify({ schemaVersion: 1, preferences, tasks: null }),
    );
    expect(loadWorkspaceState('recovery-test')?.preferences).toEqual(preferences);
    expect(loadWorkspaceState('recovery-test')?.tasks).toEqual([]);
  });

  it('does not overwrite the only corrupt source when backup storage fails', () => {
    localStorage.setItem('recovery-test', '{broken');
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    expect(loadWorkspaceState('recovery-test')).toBeNull();
    expect(() => saveWorkspaceState(preferences, [], 'recovery-test')).toThrow();
    spy.mockRestore();
    expect(localStorage.getItem('recovery-test')).toBe('{broken');
  });

  it('safely handles storage read failures', () => {
    const spy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied');
    });
    expect(loadWorkspaceState()).toBeNull();
    spy.mockRestore();
  });

  it('isolates corrupt nested diagnostics instead of restoring a page-crashing object', () => {
    const corrupt = {
      ...runningTask,
      mediaStates: [
        {
          path: 'bad.wav',
          status: 'completed',
          progress: 100,
          stage: '',
          elapsedSeconds: 1,
          qualityDiagnostics: { segments: [] },
        },
      ],
    };
    localStorage.setItem(
      'nested-corruption',
      JSON.stringify({ schemaVersion: 1, preferences, tasks: [corrupt, runningTask] }),
    );
    const restored = loadWorkspaceState('nested-corruption');
    expect(restored?.preferences).toEqual(preferences);
    expect(restored?.tasks).toHaveLength(1);
    expect(localStorage.getItem('nested-corruption.recovery-backup')).not.toBeNull();
  });

  it('keeps version-one drafts that predate optional SRT and Markdown copy fields', () => {
    const legacy = {
      schemaVersion: 1,
      preferences,
      tasks: [
        {
          ...runningTask,
          draft: {
            inputs: [],
            modelId: 'qwen3-asr-1.7b',
            basePresetId: 'en_v1',
            profileMode: 'transcript',
            overrides: {},
            effectiveParameters: preferences.parameters,
            subtitleParameters: preferences.subtitleParameters,
            output: {
              ...preferences.output,
              srtEnabled: undefined,
              preserveSourceMarkdown: undefined,
              conflictPolicy: undefined,
            },
          },
        },
      ],
    };
    localStorage.setItem('legacy-draft', JSON.stringify(legacy));
    const restored = loadWorkspaceState('legacy-draft');
    expect(restored?.tasks).toHaveLength(1);
    expect(hasReusableDraft(restored!.tasks[0]!)).toBe(true);
    expect(restored?.tasks[0]?.draft?.effectiveParameters).not.toHaveProperty(
      'recognition_profile',
    );
    expect(restored?.tasks[0]?.draft?.output).toMatchObject({
      srtEnabled: false,
      preserveSourceMarkdown: false,
      conflictPolicy: 'confirm_overwrite',
    });
  });

  it.each(['smart', 'precision'] as const)(
    'preserves the frozen %s choice in task history',
    (profile) => {
      const overrides = { recognition_profile: profile };
      const draft = {
        inputs: [],
        modelId: preferences.selectedModelId,
        basePresetId: preferences.selectedPresetId,
        profileMode: preferences.profileMode,
        overrides,
        effectiveParameters: { ...preferences.parameters, ...overrides },
        subtitleParameters: preferences.subtitleParameters,
        output: preferences.output,
      };
      saveWorkspaceState(
        preferences,
        [{ ...runningTask, draft, isCustom: true }],
        'profile-history',
      );
      const restored = loadWorkspaceState('profile-history')!;
      expect(restored.preferences.overrides).toEqual({});
      expect(hasReusableDraft(restored.tasks[0]!)).toBe(true);
      expect(restored.tasks[0]?.draft).toMatchObject(draft);
    },
  );

  it('round-trips versioned configuration and rejects invalid ranges', () => {
    expect(importPreferences(exportPreferences(preferences))).toEqual(preferences);
    expect(() =>
      importPreferences(
        JSON.stringify({
          schemaVersion: 1,
          preferences: {
            ...preferences,
            parameters: { ...preferences.parameters, chunk_length: 99 },
          },
        }),
      ),
    ).toThrow(/字段或参数范围/);
  });

  it('persists a collapsed topbar independently of its expanded height', () => {
    const folded = { ...preferences, topbarCollapsed: true, topbarHeight: 144 };
    expect(importPreferences(exportPreferences(folded))).toEqual(folded);
    expect(() =>
      importPreferences(
        exportPreferences({ ...folded, topbarCollapsed: 'yes' } as unknown as WorkspacePreferences),
      ),
    ).toThrow();
  });

  it('rebuilds inherited values from the current model instead of an obsolete full snapshot', () => {
    const restored = importPreferences(
      JSON.stringify({
        schemaVersion: 1,
        preferences: {
          ...preferences,
          parameterProfiles: undefined,
          parameters: { ...preferences.parameters, temperature: 0, initial_prompt: '' },
        },
      }),
    );
    expect(restored.parameters).not.toHaveProperty('temperature');
    expect(restored.parameters.initial_prompt).toBeNull();
    expect(restored.overrides).toEqual({});
  });

  it.each(['tiny', 'base', 'small', 'medium', 'large-v3', 'large-v3-turbo'])(
    'migrates %s preferences without relabelling or rerunning history',
    (modelId) => {
      const snapshot = {
        modelId,
        inputs: [],
        basePresetId: 'en_v1',
        output: preferences.output,
        overrides: { beam_size: 8 },
        effectiveParameters: { beam_size: 8, task: 'translate' },
        execution: { compute_type: 'int8' },
      };
      const legacy = {
        schemaVersion: 1,
        preferences: {
          ...preferences,
          selectedModelId: modelId,
          executionOptions: { device: 'cpu', cpu_threads: 2, compute_type: 'int8' },
          overrides: { beam_size: 8 },
          parameters: { beam_size: 8 },
          parameterProfiles: {
            [`${modelId}:en_v1`]: { beam_size: 8 },
            'qwen3-asr-1.7b:en_v1': { hotwords: 'Qwen' },
          },
        },
        tasks: [
          {
            ...runningTask,
            modelId,
            draft: snapshot,
            mediaStates: [{ path: 'a.wav', status: 'failed', stage: '', elapsedSeconds: 0 }],
          },
        ],
      };
      const notice = vi.fn();
      localStorage.setItem('migration-test', JSON.stringify(legacy));
      const restored = loadWorkspaceState('migration-test', notice)!;
      expect(notice).toHaveBeenCalledWith(expect.stringContaining('Qwen3-ASR 1.7B'));
      expect(JSON.parse(localStorage.getItem('migration-test.pre-qwen-preferences')!)).toEqual(
        legacy.preferences,
      );
      expect(restored.preferences).toMatchObject({
        selectedModelId: 'qwen3-asr-1.7b',
        executionOptions: { device: 'cpu', cpu_threads: 2, compute_type: 'auto' },
        overrides: { hotwords: 'Qwen' },
        theme: preferences.theme,
        output: preferences.output,
      });
      expect(restored.preferences.parameterProfiles).toEqual({
        'qwen3-asr-1.7b:en_v1': { hotwords: 'Qwen' },
      });
      expect(restored.tasks[0]).toMatchObject({ modelId, draft: snapshot, status: 'failed' });
      expect(hasReusableDraft(restored.tasks[0]!)).toBe(false);
      expect(canResumeTask(restored.tasks[0]!)).toBe(false);
      saveWorkspaceState(restored.preferences, restored.tasks, 'migration-test');
      expect(loadWorkspaceState('migration-test')!.tasks[0]).toEqual(restored.tasks[0]);
    },
  );

  it('retains Qwen overrides from the old combined parameter projection without reviving inactive options', () => {
    const effectiveParameters = {
      ...preferences.parameters,
      beam_size: 5,
      temperature: 0,
      task: 'transcribe',
      hotwords: '术语',
    };
    const modelId = preferences.selectedModelId;
    const overrides = { hotwords: '术语' };
    const draft = {
      inputs: [],
      modelId,
      basePresetId: 'en_v1',
      output: preferences.output,
      overrides,
      effectiveParameters,
    };
    localStorage.setItem(
      'migration-test',
      JSON.stringify({
        schemaVersion: 1,
        preferences: {
          ...preferences,
          overrides,
          parameters: effectiveParameters,
          parameterProfiles: {
            'large-v3:en_v1': { beam_size: 9 },
            [`${modelId}:en_v1`]: overrides,
          },
        },
        tasks: [{ ...runningTask, draft }],
      }),
    );
    const restored = loadWorkspaceState('migration-test')!;
    expect(restored.preferences.overrides).toEqual(overrides);
    expect(restored.tasks[0]?.draft?.effectiveParameters).toEqual({
      ...preferences.parameters,
      ...overrides,
    });
    expect(hasReusableDraft(restored.tasks[0]!)).toBe(true);
  });

  it.each(['mixed_zh_en', 'zh_detail_review'])(
    'removes retired recognition strategy %s while importing preferences',
    (recognitionStrategy) => {
      const imported = importPreferences(
        JSON.stringify({
          schemaVersion: 1,
          preferences: {
            ...preferences,
            recognitionStrategy,
            recognitionStrategyProfiles: { 'large-v3:cn': recognitionStrategy },
          },
        }),
      );
      expect(imported.recognitionStrategy).toBe('stable_primary');
      expect(imported).not.toHaveProperty('recognitionStrategyProfiles');
    },
  );

  it('migrates old version-one appearance fields and keeps the orange default restorable', () => {
    const legacy = JSON.parse(exportPreferences(preferences));
    delete legacy.preferences.accentPreset;
    delete legacy.preferences.customAccentColor;
    delete legacy.preferences.uiFontSize;
    delete legacy.preferences.workspaceFontSize;
    delete legacy.preferences.logFontSize;
    delete legacy.preferences.uiFontFamily;
    delete legacy.preferences.monoFontFamily;
    delete legacy.preferences.sidebarWidth;
    delete legacy.preferences.workspaceWidth;
    delete legacy.preferences.topbarHeight;
    delete legacy.preferences.topbarCollapsed;
    delete legacy.preferences.selectedModelId;
    legacy.preferences.hardwarePreference = {
      mode: 'cpu',
      gpuDeviceIndex: 0,
      cudaComputeType: 'float16',
      cpuComputeType: 'float32',
      cpuThreads: 8,
    };
    legacy.preferences.contentFontSize = 'small';
    delete legacy.preferences.output.preserveSourceMarkdown;
    legacy.preferences.output.conflictPolicy = 'fail';
    const migrated = importPreferences(JSON.stringify(legacy));
    expect(migrated).toEqual(
      expect.objectContaining({
        accentPreset: 'orange',
        customAccentColor: '#FF5B04',
        uiFontSize: 14,
        workspaceFontSize: 12,
        logFontSize: 13,
        uiFontFamily: 'system',
        monoFontFamily: 'cascadia-mono',
        sidebarWidth: 304,
        workspaceWidth: 1540,
        topbarHeight: 116,
        topbarCollapsed: false,
        selectedModelId: 'qwen3-asr-1.7b',
      }),
    );
    expect(migrated.output.preserveSourceMarkdown).toBe(false);
    expect(migrated.output.conflictPolicy).toBe('confirm_overwrite');
    expect(migrated).not.toHaveProperty('hardwarePreference');

    legacy.preferences.contentFontSize = 'balanced';
    expect(importPreferences(JSON.stringify(legacy)).workspaceFontSize).toBe(14);
    legacy.preferences.contentFontSize = 'large';
    expect(importPreferences(JSON.stringify(legacy)).workspaceFontSize).toBe(16);
  });

  it('keeps the former shared UI size as the initial workspace size', () => {
    const preSeparation = JSON.parse(exportPreferences(preferences));
    delete preSeparation.preferences.workspaceFontSize;
    delete preSeparation.preferences.sidebarWidth;
    delete preSeparation.preferences.workspaceWidth;
    delete preSeparation.preferences.topbarHeight;
    preSeparation.preferences.uiFontSize = 17;

    expect(importPreferences(JSON.stringify(preSeparation))).toEqual(
      expect.objectContaining({
        uiFontSize: 17,
        workspaceFontSize: 17,
        sidebarWidth: 304,
        workspaceWidth: 1540,
        topbarHeight: 116,
        topbarCollapsed: false,
      }),
    );
  });

  it('rejects invalid appearance ranges, colors and font identifiers', () => {
    const invalid = JSON.parse(exportPreferences(preferences));
    invalid.preferences.uiFontSize = 19;
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.uiFontSize = 14;
    invalid.preferences.workspaceFontSize = 19;
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.workspaceFontSize = 16;
    invalid.preferences.logFontSize = 9;
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.logFontSize = 12;
    invalid.preferences.customAccentColor = '#12345';
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.customAccentColor = '#123456';
    invalid.preferences.sidebarWidth = 200;
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.sidebarWidth = 320;
    invalid.preferences.workspaceWidth = 2000;
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.workspaceWidth = 1600;
    invalid.preferences.topbarHeight = 95;
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
    invalid.preferences.topbarHeight = 116;
    invalid.preferences.uiFontFamily = 'unknown';
    expect(() => importPreferences(JSON.stringify(invalid))).toThrow(/字段或参数范围/);
  });

  it('migrates the former two-line SRT default but keeps an explicit override', () => {
    const legacy = JSON.parse(exportPreferences(preferences));
    legacy.preferences.subtitleParameters.max_lines_per_cue = 2;
    legacy.preferences.subtitleOverrides = {};
    expect(importPreferences(JSON.stringify(legacy)).subtitleParameters.max_lines_per_cue).toBe(1);

    legacy.preferences.subtitleOverrides = { max_lines_per_cue: 2 };
    expect(importPreferences(JSON.stringify(legacy)).subtitleParameters.max_lines_per_cue).toBe(2);
  });
});

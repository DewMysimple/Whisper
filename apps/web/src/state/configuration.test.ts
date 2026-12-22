import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { desktopBridge } from '../bridge';
import { MODEL_IDS, PRESET_IDS } from '../contracts/desktop';
import { PARAMETER_GROUPS } from '../data/parameterPresentation';
import { PARAMETER_RULES, isParameters, isParameterValue } from './parameterValidation';
import { useWorkspace } from './workspace';
import { exportPreferences, importPreferences } from './persistence';
import { preferencesFromState } from './workspacePersistence';

describe('model and parameter workbench', () => {
  beforeEach(() => {
    useWorkspace.setState({
      parameterProfiles: {},
      tasks: [],
      startingTask: false,
      pendingOverwrite: null,
      pendingShutdownStart: null,
      finishAction: 'none',
      hostStatus: { state: 'ready', pid: 1, launchKind: 'mock', error: null },
    });
    useWorkspace.getState().selectModel('qwen3-asr-1.7b');
    useWorkspace.getState().selectProfile('transcript', 'cn2');
  });
  afterEach(() => vi.restoreAllMocks());

  it('provides exactly one field for every supported public parameter', () => {
    const keys = PARAMETER_GROUPS.flatMap((group) => group.keys);
    expect(new Set(keys).size).toBe(keys.length);
    expect([...keys].sort()).toEqual(Object.keys(PARAMETER_RULES).sort());
    expect(isParameterValue('max_new_tokens', 441)).toBe(false);
    expect(isParameterValue('chunk_length', 3.5)).toBe(false);
  });

  it('isolates Qwen options and restores previous profiles on switch back', () => {
    const store = useWorkspace.getState;
    store().setParameter('chunk_length', 8);
    store().selectModel('qwen3-asr-0.6b');
    expect(store().overrides).toEqual({});
    store().setParameter('language', 'he');
    expect(store().overrides).toEqual({});
    store().setParameter('hotwords', '本地术语');
    expect(store().overrides).toEqual({ hotwords: '本地术语' });
    store().selectModel('qwen3-asr-1.7b');
    expect(store().parameters.chunk_length).toBe(8);
    expect(store().overrides).toEqual({ chunk_length: 8 });
    store().selectModel('qwen3-asr-0.6b');
    expect(store().overrides).toEqual({ hotwords: '本地术语' });
  });

  it('keeps every original Qwen preset unchanged after switching back to standard', () => {
    const store = useWorkspace.getState;
    for (const modelId of MODEL_IDS) {
      store().selectModel(modelId);
      for (const presetId of PRESET_IDS) {
        store().selectProfile('transcript', presetId);
        const original = JSON.stringify(store().parameters);
        expect(store().parameters).not.toHaveProperty('recognition_profile');
        expect(isParameters(store().parameters)).toBe(true);
        store().setParameter('recognition_profile', 'precision');
        expect(store().overrides).toEqual({ recognition_profile: 'precision' });
        store().setParameter('recognition_profile', 'standard');
        expect(JSON.stringify(store().parameters)).toBe(original);
        expect(store().overrides).toEqual({});
        expect(store().parameterProfiles).toEqual({});
      }
    }
    expect(isParameters({ ...store().parameters, recognition_profile: 'stable_primary' })).toBe(
      false,
    );
    expect(isParameters({ recognition_profile: 'smart' })).toBe(false);
  });

  it('round-trips recognition profiles by model and preset without changing the legacy strategy', () => {
    const store = useWorkspace.getState;
    store().setParameter('recognition_profile', 'smart');
    store().selectModel('qwen3-asr-0.6b');
    expect(store().overrides).toEqual({});
    store().setParameter('recognition_profile', 'precision');
    store().selectProfile('transcript', 'en_v1');
    expect(store().overrides).toEqual({});
    store().selectProfile('subtitle', 'cn2');
    const restored = importPreferences(exportPreferences(preferencesFromState(store())));
    expect(restored.parameters.recognition_profile).toBe('precision');
    expect(restored.recognitionStrategy).toBe('stable_primary');
    expect(restored.parameterProfiles).toEqual({
      'qwen3-asr-1.7b:cn2': { recognition_profile: 'smart' },
      'qwen3-asr-0.6b:cn2': { recognition_profile: 'precision' },
    });
    store().resetParameter();
    expect(store().overrides).toEqual({});
    store().selectModel('qwen3-asr-1.7b');
    expect(store().parameters.recognition_profile).toBe('smart');
    store().resetParameter('recognition_profile');
    expect(store().parameterProfiles).toEqual({});
  });

  it('uses backend-specific hardware capabilities in the preview', async () => {
    const qwen = await desktopBridge.getHardwareCapabilities('qwen3-asr-1.7b');
    expect(qwen.devices.find((item) => item.device === 'cpu')?.computeTypes).toEqual(['float32']);
    expect(qwen.devices.find((item) => item.device === 'cuda')?.computeTypes).not.toContain(
      'int8_float16',
    );
    const lighter = await desktopBridge.getHardwareCapabilities('qwen3-asr-0.6b');
    expect(lighter).toEqual(qwen);
  });

  it('isolates all supported model/preset profiles and persists null, numeric and text overrides', () => {
    const store = useWorkspace.getState;
    store().setParameter('min_silence_duration_ms', 0);
    store().setParameter('language', 'zh');
    store().setParameter('initial_prompt', 'Whisper\n中文');
    store().setParameter('max_new_tokens', null);
    store().selectModel('qwen3-asr-0.6b');
    expect(store().overrides).toEqual({});
    store().setParameter('chunk_length', 8);
    store().selectProfile('transcript', 'en_v2');
    expect(store().overrides).toEqual({});
    store().setParameter('language', 'en');
    store().selectModel('qwen3-asr-1.7b');
    expect(store().parameters.language).toBeNull();
    store().selectProfile('transcript', 'cn2');
    expect(store().overrides).toEqual({
      min_silence_duration_ms: 0,
      language: 'zh',
      initial_prompt: 'Whisper\n中文',
      max_new_tokens: null,
    });
    const restored = importPreferences(exportPreferences(preferencesFromState(store())));
    expect(restored.parameterProfiles['qwen3-asr-0.6b:cn2']).toEqual({ chunk_length: 8 });
    expect(restored.overrides).toEqual(store().overrides);
    store().resetParameter('min_silence_duration_ms');
    expect(store().parameters.min_silence_duration_ms).toEqual(2000);
    expect(store().overrides).not.toHaveProperty('min_silence_duration_ms');
  });

  it('freezes custom options into submission while later UI edits affect only future tasks', async () => {
    const start = vi
      .spyOn(desktopBridge, 'startTranscription')
      .mockResolvedValue({ taskId: 'config-snapshot' });
    useWorkspace.setState({
      inputs: [{ id: 'a', path: 'fixture.wav', valid: true, kind: 'file', origin: 'dialog' }],
    });
    const store = useWorkspace.getState;
    store().setParameter('chunk_length', 24);
    store().setParameter('vad_threshold', 0.65);
    store().setParameter('max_new_tokens', 380);
    store().setParameter('recognition_profile', 'smart');
    await store().startTask();
    expect(start).toHaveBeenCalledOnce();
    const submitted = start.mock.calls[0]![0];
    expect(submitted.overrides).toEqual({
      chunk_length: 24,
      vad_threshold: 0.65,
      max_new_tokens: 380,
      recognition_profile: 'smart',
    });
    store().setParameter('recognition_profile', 'standard');
    expect(submitted.effectiveParameters.recognition_profile).toBe('smart');
    expect(submitted.effectiveParameters.word_timestamps).toBe(false);
    expect(submitted.recognitionStrategy).toBe('stable_primary');
    store().selectModel('qwen3-asr-0.6b');
    store().setParameter('vad_threshold', 0.8);
    expect(submitted.modelId).toBe('qwen3-asr-1.7b');
    expect(submitted.effectiveParameters.vad_threshold).toBe(0.65);
  });

  it('stops unsupported alignment before loading a model and allows text-only recognition', async () => {
    const start = vi
      .spyOn(desktopBridge, 'startTranscription')
      .mockResolvedValue({ taskId: 'supported' });
    useWorkspace.setState({
      inputs: [{ id: 'a', path: 'fixture.wav', valid: true, kind: 'file', origin: 'dialog' }],
    });
    const store = useWorkspace.getState;
    store().setParameter('language', 'ar');
    store().selectProfile('subtitle', 'cn2');
    await store().startTask();
    expect(store().lastError).toContain('不支持逐词对齐');
    expect(start).not.toHaveBeenCalled();
    store().selectProfile('transcript', 'cn2');
    await store().startTask();
    expect(start).toHaveBeenCalledOnce();
    expect(start.mock.calls[0]![0].overrides).toEqual({ language: 'ar' });
  });

  it('normalizes prompts and records mandatory SRT alignment without changing the saved text profile', async () => {
    const start = vi
      .spyOn(desktopBridge, 'startTranscription')
      .mockResolvedValue({ taskId: 'srt-config' });
    useWorkspace.setState({
      inputs: [{ id: 'a', path: 'fixture.wav', valid: true, kind: 'file', origin: 'dialog' }],
    });
    const store = useWorkspace.getState;
    store().setParameter('initial_prompt', '  中文\r\nWhisper  ');
    store().setParameter('recognition_profile', 'precision');
    expect(store().parameters.initial_prompt).toBe('中文\nWhisper');
    store().selectProfile('subtitle', 'cn2');
    expect(store().parameters.word_timestamps).toBe(false);
    await store().startTask();
    expect(start.mock.calls[0]![0].effectiveParameters).toMatchObject({
      word_timestamps: true,
      recognition_profile: 'precision',
    });
    expect(store().parameters.word_timestamps).toBe(false);
  });
});

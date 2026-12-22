import { describe, expect, it } from 'vitest';

import {
  normalizePromptText,
  profileOverrides,
  profileParameters,
  withProfileOverrides,
} from './parameterProfiles';

describe('model and preset parameter profiles', () => {
  it('isolates overrides across both model and preset dimensions', () => {
    let profiles = {};
    profiles = withProfileOverrides(profiles, 'qwen3-asr-1.7b', 'en_v1', {
      chunk_length: 7,
      min_silence_duration_ms: 0,
    });
    profiles = withProfileOverrides(profiles, 'qwen3-asr-0.6b', 'en_v1', {
      chunk_length: 9,
    });

    expect(profileOverrides(profiles, 'qwen3-asr-1.7b', 'en_v1')).toEqual({
      chunk_length: 7,
      min_silence_duration_ms: 0,
    });
    expect(profileParameters(profiles, 'qwen3-asr-0.6b', 'en_v1').chunk_length).toBe(9);
    expect(profileParameters(profiles, 'qwen3-asr-1.7b', 'en_v2').chunk_length).toBe(30);
  });

  it('keeps line breaks, removes invalid controls and enforces 4000 Unicode characters', () => {
    const normalized = normalizePromptText(`A\r\nB\u0000${'😀'.repeat(4000)}`);

    expect(normalized.startsWith('A\nB')).toBe(true);
    expect(normalized).not.toContain('\u0000');
    expect(Array.from(normalized)).toHaveLength(4000);
  });

  it('rejects unsupported parameters and language codes', () => {
    const profiles = withProfileOverrides({}, 'qwen3-asr-1.7b', 'en_v2', {
      language: 'he',
      ...{ task: 'translate' },
    });
    expect(profiles).toEqual({});
  });
});

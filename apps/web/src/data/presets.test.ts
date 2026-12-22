import { describe, expect, it } from 'vitest';
import { DEFAULT_MODEL_ID, MODEL_IDS, PRESET_IDS } from '../contracts/desktop';
import { supportedLanguages } from './models';
import { getPreset } from './presets';

describe('local ASR catalog', () => {
  it('defaults to the larger model and exposes just the two ASR models', () => {
    expect(DEFAULT_MODEL_ID).toBe('qwen3-asr-1.7b');
    expect(MODEL_IDS).toEqual(['qwen3-asr-1.7b', 'qwen3-asr-0.6b']);
  });
  it.each(MODEL_IDS)('shares the four text presets on %s', (modelId) => {
    expect(supportedLanguages(modelId)).toContain('zh');
    for (const id of PRESET_IDS) {
      const { parameters } = getPreset(id, modelId);
      expect(parameters).toMatchObject({
        language: null,
        word_timestamps: false,
        vad_filter: true,
        chunk_length: 30,
        max_new_tokens: 440,
      });
      expect(Object.keys(parameters)).toHaveLength(13);
    }
  });
});

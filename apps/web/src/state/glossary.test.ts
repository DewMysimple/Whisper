import { describe, expect, it } from 'vitest';
import {
  appendGlossary,
  extractCandidates,
  glossaryTerms,
  HOTWORD_LIMIT,
  readGlossaries,
} from './glossary';

describe('project terms', () => {
  it('keeps the first spelling, meaningful punctuation and multiword names', () => {
    const terms = glossaryTerms(
      '1. C++，C#、Ｃ＋＋;Qwen3-ASR\tqwen3-asr\n• Visual   Studio Code；张老师,张老师',
    );
    expect(terms).toEqual(['C++', 'C#', 'Qwen3-ASR', 'Visual Studio Code', '张老师']);
    expect(glossaryTerms(terms.join('\n'))).toEqual(terms);
    expect(glossaryTerms(' \r\n； 、 , \t')).toEqual([]);
  });

  it('extracts reviewable names without retaining surrounding prose', () => {
    expect(
      extractCandidates(
        '介绍《声学入门》，“采样率”，还有 Qwen3-ASR、C++ 和 iPhone。使用 Visual Studio Code。',
      ),
    ).toEqual(['声学入门', '采样率', 'Qwen3-ASR', 'C++', 'iPhone', 'Visual Studio Code']);
    expect(extractCandidates('这是一段普通话。' + 'a'.repeat(100000))).toEqual([]);
  });

  it('never normalizes or replaces existing manual hints when adding a list', () => {
    const current = 'pytorch；顾老师，Visual  Studio Code';
    const next = appendGlossary(current, glossaryTerms('PyTorch, Visual Studio Code, Qwen3'));
    expect(next).toBe(current + '\nQwen3');
    expect(appendGlossary(next, ['Qwen3'])).toBe(next);
    expect(appendGlossary(current, [])).toBe(current);
    expect(appendGlossary('', [])).toBe('');
  });

  it('refuses to replace malformed libraries and respects the generated code-point limit', () => {
    const key = 'glossary-test';
    const named = { name: '工作', text: '𠮷'.repeat(HOTWORD_LIMIT) };
    localStorage.setItem(key, JSON.stringify([named]));
    expect(readGlossaries(key)).toEqual([named]);
    for (const raw of [
      '{',
      'null',
      JSON.stringify([named, named]),
      JSON.stringify([{ ...named, text: named.text + 'X' }]),
      JSON.stringify([{ name: '', text: 2 }]),
    ]) {
      localStorage.setItem(key, raw);
      expect(readGlossaries(key)).toBeNull();
      expect(localStorage.getItem(key)).toBe(raw);
    }
    localStorage.removeItem(key);
  });
});

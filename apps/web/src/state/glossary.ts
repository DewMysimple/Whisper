import { PARAMETER_SCHEMA } from '../data/presetCatalog.generated';
import { isParameterValue } from './parameterValidation';

export const HOTWORD_LIMIT = PARAMETER_SCHEMA.properties.hotwords.anyOf[0].maxLength;
export const GLOSSARY_NAME_LIMIT = 40;
export const GLOSSARY_LIMIT = 50;
export interface Glossary {
  name: string;
  text: string;
}

function key(term: string): string {
  return term.normalize('NFKC').toLowerCase();
}

/** Preserve the spelling of the first occurrence, including multiword product names. */
export function glossaryTerms(text: string): string[] {
  const unique = new Map<string, string>();
  for (const item of text.split(/[\r\n\t,，、;；]+/)) {
    const term = item
      .replace(/^\s*(?:[-*•]|\d+[.)）])\s+/u, '')
      .replace(/\s+/gu, ' ')
      .trim();
    if (term && !unique.has(key(term))) unique.set(key(term), term);
  }
  return [...unique.values()];
}

/** A local, editable shortlist. Never send the source paragraph to recognition. */
export function extractCandidates(text: string): string[] {
  const matches = text.matchAll(
    /[“「『《"]([^”」』》"\r\n]{1,64})[”」』》"]|(?<![a-zA-Z0-9])(?:[a-z]*[A-Z][a-zA-Z0-9]*(?:[.-][a-zA-Z0-9]+)*[+#]*)(?: +[A-Z][a-zA-Z0-9]*(?:[.-][a-zA-Z0-9]+)*[+#]*)*/g,
  );
  return glossaryTerms([...matches].map(([match, quoted]) => quoted ?? match).join('\n'));
}

/** Append once, without rewriting the user's existing punctuation or capitalization. */
export function appendGlossary(current: string, terms: string[]): string {
  const existing = new Set(glossaryTerms(current).map(key));
  return [current, ...terms.filter((term) => !existing.has(key(term)))].filter(Boolean).join('\n');
}

/** Keep the original data untouched when the local library is damaged or inaccessible. */
export function readGlossaries(storageKey: string): Glossary[] | null {
  try {
    const stored = localStorage.getItem(storageKey);
    if (stored === null) return [];
    const items: unknown = JSON.parse(stored);
    if (!Array.isArray(items) || items.length > GLOSSARY_LIMIT) return null;
    const names = new Set<string>();
    for (const item of items) {
      if (
        typeof item?.name !== 'string' ||
        !item.name.trim() ||
        item.name.length > GLOSSARY_NAME_LIMIT ||
        names.has(item.name) ||
        typeof item.text !== 'string' ||
        !item.text.trim() ||
        !isParameterValue('hotwords', item.text)
      )
        return null;
      names.add(item.name);
    }
    return items;
  } catch {
    return null;
  }
}

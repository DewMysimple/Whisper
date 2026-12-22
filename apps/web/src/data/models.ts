import type { ModelId, EditableParameters } from '../contracts/desktop';
import { MODEL_CAPABILITIES } from '../contracts/modelCatalog.generated';

export function isModelId(value: unknown): value is ModelId {
  return typeof value === 'string' && Object.hasOwn(MODEL_CAPABILITIES, value);
}

// These v1 identifiers are accepted only for importing old preferences and
// showing read-only task history, never for running or discovering models.
export function isRetiredModel(value: unknown): boolean {
  return typeof value === 'string' && /^(tiny|base|small|medium|large-v3(-turbo)?)$/.test(value);
}

export function getModelLabel(modelId: string): string {
  return isModelId(modelId) ? MODEL_CAPABILITIES[modelId].label : `${modelId}（已下线）`;
}

export function supportsDecodingDiagnostics(modelId: string): boolean {
  return isModelId(modelId)
    ? MODEL_CAPABILITIES[modelId].decodingDiagnostics
    : isRetiredModel(modelId);
}

export function supportsAlignment(modelId: ModelId, language: string | null): boolean {
  const languages: readonly string[] = MODEL_CAPABILITIES[modelId].alignmentLanguages;
  return language === null || languages.includes(language);
}

export function alignmentProblem(
  modelId: ModelId,
  parameters: EditableParameters,
  srtEnabled: boolean,
): string | null {
  if (
    (srtEnabled || parameters.word_timestamps) &&
    !supportsAlignment(modelId, parameters.language)
  ) {
    return `${parameters.language} 不支持逐词对齐，请在参数调节中更换语言或仅转录文本。`;
  }
  return null;
}

export function supportedLanguages(modelId: ModelId): readonly string[] {
  return MODEL_CAPABILITIES[modelId].languages;
}

export function supportsParameter(modelId: ModelId, name: string): boolean {
  const parameters: readonly string[] | null = MODEL_CAPABILITIES[modelId].parameters;
  return parameters === null || parameters.includes(name);
}

export function supportsLanguage(modelId: ModelId, value: unknown): boolean {
  const languages: readonly string[] | null = MODEL_CAPABILITIES[modelId].languages;
  return value === null || languages === null || languages.includes(String(value));
}

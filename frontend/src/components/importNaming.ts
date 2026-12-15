export const MAX_DATASET_NAME_LENGTH = 120

export function datasetNameKey(value: string): string {
  return value.normalize('NFKC').trim().toLowerCase()
}

export function sourceFileKey(value: string): string {
  return datasetNameKey(value)
}

export function collectDatasetNameKeys(names: Iterable<string>): Set<string> {
  const keys = new Set<string>()
  for (const name of names) {
    const key = datasetNameKey(name)
    if (key) keys.add(key)
  }
  return keys
}

export function suggestUniqueDatasetName(
  baseName: string,
  usedKeys: ReadonlySet<string>,
  maxLength: number = MAX_DATASET_NAME_LENGTH,
): string {
  const trimmed = baseName.trim()
  const fallback = trimmed || '数据集'
  const initial = fallback.slice(0, maxLength)
  if (!usedKeys.has(datasetNameKey(initial))) return initial
  for (let index = 2; index <= 9999; index += 1) {
    const suffix = `-${index}`
    const stem = fallback
      .slice(0, Math.max(1, maxLength - suffix.length))
      .trimEnd()
    const candidate = `${stem || '数据集'}${suffix}`.slice(0, maxLength)
    if (!usedKeys.has(datasetNameKey(candidate))) return candidate
  }
  const fallbackSuffix = `-${Date.now().toString(36)}`
  const stem = fallback
    .slice(0, Math.max(1, maxLength - fallbackSuffix.length))
    .trimEnd()
  return `${stem || '数据集'}${fallbackSuffix}`.slice(0, maxLength)
}

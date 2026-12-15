import type { DatasetMetadata } from '../types'

export const PUBLIC_TARGET = '__public__'
export const SQL_SOURCE_NAME = 'SQL 查询结果'

export function isSqlResultDataset(
  dataset: Pick<DatasetMetadata, 'sourceFileName' | 'sheetName'>,
): boolean {
  return (
    dataset.sourceFileName === SQL_SOURCE_NAME ||
    (dataset.sheetName === '查询结果' &&
      (dataset.sourceFileName ?? '').includes('SQL'))
  )
}

export function shortFingerprint(value: string | null | undefined): string | null {
  const trimmed = (value ?? '').trim()
  if (!trimmed) return null
  return trimmed.length > 16 ? `${trimmed.slice(0, 12)}…` : trimmed
}

export function countDatasetNames(
  datasets: DatasetMetadata[],
): Map<string, number> {
  const counts = new Map<string, number>()
  for (const dataset of datasets) {
    counts.set(dataset.name, (counts.get(dataset.name) ?? 0) + 1)
  }
  return counts
}

export function datasetVisibleInScope(
  dataset: DatasetMetadata,
  scopeId: string | null,
): boolean {
  if (scopeId === null) {
    return dataset.taskId === null || Boolean(dataset.linkedPublic)
  }
  return (
    dataset.taskId === null ||
    dataset.taskId === scopeId ||
    Boolean(dataset.linkedPublic) ||
    (dataset.linkedTaskIds ?? []).includes(scopeId)
  )
}

export type ScopeRelation = 'owned' | 'referenced' | 'public'

export function relationInScope(
  dataset: DatasetMetadata,
  scopeId: string | null,
): ScopeRelation {
  if (scopeId === null) {
    return dataset.taskId === null ? 'owned' : 'referenced'
  }
  if (dataset.taskId === scopeId) return 'owned'
  if ((dataset.linkedTaskIds ?? []).includes(scopeId)) return 'referenced'
  return 'public'
}

export function SourceFlow({
  dataset,
  inline = false,
}: {
  dataset: DatasetMetadata
  inline?: boolean
}) {
  const sqlResult = isSqlResultDataset(dataset)
  const sourceName = dataset.sourceFileName?.trim() || '未知来源'
  const sheetName = dataset.sheetName?.trim() || '未知工作表'
  return (
    <span className={`g-flow${inline ? ' g-flow-inline' : ''}`}>
      {sqlResult ? (
        <>
          <span className="g-sql-tag">SQL 结果</span>
          <span className="g-flow-arrow" aria-hidden="true">
            →
          </span>
          <span className="g-flow-name">{dataset.name}</span>
        </>
      ) : (
        <>
          <span className="g-flow-node" title={sourceName}>
            {sourceName}
          </span>
          <span className="g-flow-arrow" aria-hidden="true">
            →
          </span>
          <span className="g-flow-node" title={sheetName}>
            {sheetName}
          </span>
          <span className="g-flow-arrow" aria-hidden="true">
            →
          </span>
          <span className="g-flow-name">{dataset.name}</span>
        </>
      )}
    </span>
  )
}

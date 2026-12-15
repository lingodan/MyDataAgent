export const LOOKUP_LIST_COLUMNS = ['投保人客户号', '被保人客户号'] as const
export const LOOKUP_PORTRAIT_KEY_COLUMN = '客户号'
export const LOOKUP_PORTRAIT_VALUE_COLUMN = '客户基础画像'
export const LOOKUP_PORTRAIT_TIME_COLUMN = '画像生成时间'

export type LookupRole = 'list' | 'portrait'
export type LookupScope = 'applicant' | 'insured' | 'both'

export interface LookupColumn {
  name: string
  type?: string
}

export interface LookupDataset {
  id: string
  name: string
  columns: LookupColumn[]
  taskId: string | null
}

export interface LookupCandidate {
  dataset: LookupDataset
  role: LookupRole
  id: string
  name: string
  taskId: string | null
  availableColumns: string[]
  missingColumns: string[]
  score: number
  nameMatched: boolean
  scopeRank: number
  usable: boolean
}

export interface LookupScopeAvailability {
  applicant: boolean
  insured: boolean
  both: boolean
}

export interface LookupSqlOptions {
  listColumns: LookupColumn[]
  portraitColumns: LookupColumn[]
  scope: LookupScope
  includeMissingMarker?: boolean
}

export interface AliasNote {
  alias: string
  note: string
}

function quoteLookupIdentifier(name: string): string {
  return `"${name.replace(/"/g, '""')}"`
}

function findColumnName(
  columns: LookupColumn[],
  wanted: string,
): string | null {
  const exact = columns.find((column) => column.name === wanted)
  if (exact) return exact.name
  const trimmed = columns.find((column) => column.name.trim() === wanted)
  return trimmed ? trimmed.name : null
}

function hasColumn(columns: LookupColumn[], wanted: string): boolean {
  return findColumnName(columns, wanted) !== null
}

export function isLookupRoleEligible(
  dataset: Pick<LookupDataset, 'columns'>,
  role: LookupRole,
): boolean {
  if (role === 'list') {
    return LOOKUP_LIST_COLUMNS.some((column) =>
      hasColumn(dataset.columns, column),
    )
  }
  return (
    hasColumn(dataset.columns, LOOKUP_PORTRAIT_KEY_COLUMN) &&
    hasColumn(dataset.columns, LOOKUP_PORTRAIT_VALUE_COLUMN)
  )
}

export function getLookupScopeAvailability(
  columns: LookupColumn[],
): LookupScopeAvailability {
  const applicant = hasColumn(columns, '投保人客户号')
  const insured = hasColumn(columns, '被保人客户号')
  return {
    applicant,
    insured,
    both: applicant && insured,
  }
}

function roleNameMatches(name: string, role: LookupRole): boolean {
  const pattern =
    role === 'list'
      ? /名单|清单|列表|明细/
      : /画像|基础信息|基础资料|基本信息|档案/
  return pattern.test(name)
}

function scopeRank(dataset: LookupDataset, activeTaskId: string | null): number {
  if (activeTaskId && dataset.taskId === activeTaskId) return 0
  if (dataset.taskId === null) return 1
  return 2
}

export function rankLookupCandidates(
  datasets: LookupDataset[],
  role: LookupRole,
  activeTaskId: string | null = null,
): LookupCandidate[] {
  const requiredColumns =
    role === 'list'
      ? [...LOOKUP_LIST_COLUMNS]
      : [LOOKUP_PORTRAIT_KEY_COLUMN, LOOKUP_PORTRAIT_VALUE_COLUMN]

  return datasets
    .map((dataset): LookupCandidate => {
      const availableColumns = requiredColumns.filter((column) =>
        hasColumn(dataset.columns, column),
      )
      const missingColumns = requiredColumns.filter(
        (column) => !hasColumn(dataset.columns, column),
      )
      const usable =
        role === 'list'
          ? availableColumns.length > 0
          : missingColumns.length === 0
      return {
        dataset,
        role,
        id: dataset.id,
        name: dataset.name,
        taskId: dataset.taskId,
        availableColumns,
        missingColumns,
        score: availableColumns.length,
        nameMatched: roleNameMatches(dataset.name, role),
        scopeRank: scopeRank(dataset, activeTaskId),
        usable,
      }
    })
    .filter((candidate) => candidate.score > 0)
    .sort(
      (left, right) =>
        right.score - left.score ||
        Number(right.nameMatched) - Number(left.nameMatched) ||
        left.scopeRank - right.scopeRank ||
        left.name.localeCompare(right.name) ||
        left.id.localeCompare(right.id),
    )
}

export function detectListLookupIntent(question: string): boolean {
  const text = question.trim()
  if (!text) return false
  if (/包含|提及/.test(text)) return false
  const hasTarget = /(客户|人员|投保人|被保人|用户|名单|清单)/.test(text)
  const hasIntent =
    /(名单|清单|基础信息|基础资料|基本信息|画像|档案)/.test(text)
  return hasTarget && hasIntent
}

export function composeQuestionWithAliasNotes(
  question: string,
  notes: AliasNote[],
): string {
  const present = notes.filter((item) => item.note.trim() !== '')
  if (present.length === 0) return question
  const lines = present.map(
    (item) => `- ${item.alias}：${item.note.trim()}`,
  )
  const header = '补充业务含义（用户填写）：'
  const base = question.trim() === '' ? '' : `${question}\n\n`
  return `${base}${header}\n${lines.join('\n')}`
}

export function shortDatasetId(id: string): string {
  return id.length > 10 ? `${id.slice(0, 8)}…` : id
}

function buildIdSelect(listColumn: string): string {
  const column = quoteLookupIdentifier(listColumn)
  return [
    `    SELECT DISTINCT TRIM(CAST(${column} AS VARCHAR)) AS "客户号"`,
    '    FROM dataset_0',
    `    WHERE ${column} IS NOT NULL`,
    `      AND TRIM(CAST(${column} AS VARCHAR)) <> ''`,
  ].join('\n')
}

export function generateLookupSql(options: LookupSqlOptions): string {
  const { listColumns, portraitColumns, scope } = options
  const includeMissingMarker = options.includeMissingMarker !== false

  const scopeAvailability = getLookupScopeAvailability(listColumns)
  if (scope === 'applicant' && !scopeAvailability.applicant) {
    throw new Error('名单表缺少字段：投保人客户号')
  }
  if (scope === 'insured' && !scopeAvailability.insured) {
    throw new Error('名单表缺少字段：被保人客户号')
  }
  if (scope === 'both' && !scopeAvailability.both) {
    throw new Error('“两者合并去重”需要名单表同时包含投保人客户号与被保人客户号')
  }

  const portraitKey = findColumnName(
    portraitColumns,
    LOOKUP_PORTRAIT_KEY_COLUMN,
  )
  const portraitValue = findColumnName(
    portraitColumns,
    LOOKUP_PORTRAIT_VALUE_COLUMN,
  )
  if (!portraitKey || !portraitValue) {
    const missing: string[] = []
    if (!portraitKey) missing.push(LOOKUP_PORTRAIT_KEY_COLUMN)
    if (!portraitValue) missing.push(LOOKUP_PORTRAIT_VALUE_COLUMN)
    throw new Error(`画像表缺少字段：${missing.join('、')}`)
  }

  const applicantColumn = findColumnName(listColumns, '投保人客户号')
  const insuredColumn = findColumnName(listColumns, '被保人客户号')
  const idSelects: string[] = []
  if ((scope === 'applicant' || scope === 'both') && applicantColumn) {
    idSelects.push(buildIdSelect(applicantColumn))
  }
  if ((scope === 'insured' || scope === 'both') && insuredColumn) {
    idSelects.push(buildIdSelect(insuredColumn))
  }
  if (idSelects.length === 0) {
    throw new Error('当前统计口径没有可用的客户号字段')
  }
  const idsSql = idSelects.join('\n  UNION\n')

  const portraitKeySql = quoteLookupIdentifier(portraitKey)
  const portraitValueSql = quoteLookupIdentifier(portraitValue)
  const portraitTime = findColumnName(
    portraitColumns,
    LOOKUP_PORTRAIT_TIME_COLUMN,
  )

  const rankOrder: string[] = []
  if (portraitTime) {
    rankOrder.push(
      `TRY_CAST(${quoteLookupIdentifier(portraitTime)} AS TIMESTAMP) DESC NULLS LAST`,
    )
  }
  rankOrder.push(
    `TRIM(CAST(${portraitValueSql} AS VARCHAR)) ASC`,
  )

  const rankedSql = [
    '  ranked AS (',
    '    SELECT',
    '      TRIM(CAST(' + portraitKeySql + ' AS VARCHAR)) AS "客户号",',
    `      ${portraitValueSql} AS "客户基础画像",`,
    '      ROW_NUMBER() OVER (',
    '        PARTITION BY TRIM(CAST(' + portraitKeySql + ' AS VARCHAR))',
    '        ORDER BY',
    `          ${rankOrder.join(',\n          ')}`,
    '      ) AS "_rn"',
    '    FROM dataset_1',
    `    WHERE ${portraitKeySql} IS NOT NULL`,
    `      AND TRIM(CAST(${portraitKeySql} AS VARCHAR)) <> ''`,
    `      AND ${portraitValueSql} IS NOT NULL`,
    `      AND TRIM(CAST(${portraitValueSql} AS VARCHAR)) <> ''`,
    '  )',
  ].join('\n')

  const markerLine = includeMissingMarker
    ? [
        '  CASE',
        '    WHEN ranked."客户基础画像" IS NULL THEN \'缺失画像\'',
        '    ELSE \'有画像\'',
        '  END AS "画像状态"',
      ].join('\n')
    : null

  const outerLines = [
    'SELECT',
    '  ids."客户号" AS "客户号",',
    '  ranked."客户基础画像" AS "客户基础画像"',
  ]
  if (markerLine) {
    outerLines[outerLines.length - 1] = `${outerLines[outerLines.length - 1]},`
    outerLines.push(markerLine)
  }
  outerLines.push(
    'FROM ids',
    'LEFT JOIN ranked',
    '  ON ranked."客户号" = ids."客户号"',
    '  AND ranked."_rn" = 1',
    'ORDER BY ids."客户号"',
  )

  return [
    'WITH',
    '  ids AS (',
    idsSql,
    '  ),',
    rankedSql,
    outerLines.join('\n'),
  ].join('\n')
}

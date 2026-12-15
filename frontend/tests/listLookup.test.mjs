import assert from 'node:assert/strict'
import {
  composeQuestionWithAliasNotes,
  detectListLookupIntent,
  generateLookupSql,
  getLookupScopeAvailability,
  rankLookupCandidates,
  shortDatasetId,
} from '../src/components/listLookup.ts'

const listColumnsBoth = [{ name: '投保人客户号' }, { name: '被保人客户号' }]
const listColumnsApplicant = [{ name: '投保人客户号' }]
const portraitColumns = [
  { name: '客户号' },
  { name: '客户基础画像' },
  { name: '画像生成时间' },
]
const portraitColumnsNoTime = [{ name: '客户号' }, { name: '客户基础画像' }]

assert.equal(detectListLookupIntent('查询所有拓宽未续保客户的基础信息'), true)
assert.equal(detectListLookupIntent('查询所有客户基础资料'), true)
assert.equal(detectListLookupIntent('导出客户名单'), true)
assert.equal(detectListLookupIntent('查询客户画像'), true)
assert.equal(detectListLookupIntent('按机构编码统计保单数和总保费'), false)
assert.equal(detectListLookupIntent('统计客户保单数量'), false)
assert.equal(detectListLookupIntent('查询所有包含续保的客户基础信息'), false)
assert.equal(detectListLookupIntent('提及续保的客户画像'), false)
assert.equal(detectListLookupIntent(''), false)

assert.deepEqual(getLookupScopeAvailability(listColumnsBoth), {
  applicant: true,
  insured: true,
  both: true,
})
assert.deepEqual(getLookupScopeAvailability(listColumnsApplicant), {
  applicant: true,
  insured: false,
  both: false,
})
assert.deepEqual(getLookupScopeAvailability([]), {
  applicant: false,
  insured: false,
  both: false,
})

const activeTaskId = 'task-1'
const datasets = [
  {
    id: 'ds-public-both',
    name: '客户名单',
    taskId: null,
    columns: listColumnsBoth,
  },
  {
    id: 'ds-task-both',
    name: '客户名单',
    taskId: activeTaskId,
    columns: listColumnsBoth,
  },
  {
    id: 'ds-task-one',
    name: '客户名单',
    taskId: activeTaskId,
    columns: listColumnsApplicant,
  },
  {
    id: 'ds-task-both-noname',
    name: '数据表',
    taskId: activeTaskId,
    columns: listColumnsBoth,
  },
  {
    id: 'ds-unrelated',
    name: '机构表',
    taskId: activeTaskId,
    columns: [{ name: '机构编码' }],
  },
]

const rankedList = rankLookupCandidates(datasets, 'list', activeTaskId)
assert.deepEqual(
  rankedList.map((candidate) => candidate.id),
  [
    'ds-task-both',
    'ds-public-both',
    'ds-task-both-noname',
    'ds-task-one',
  ],
)
assert.equal(rankedList[0].score, 2)
assert.equal(rankedList[0].nameMatched, true)
assert.equal(rankedList[0].scopeRank, 0)
assert.equal(rankedList[1].scopeRank, 1)
assert.equal(rankedList[3].availableColumns.length, 1)
assert.equal(rankedList[3].usable, true)
assert.ok(!rankedList.some((candidate) => candidate.id === 'ds-unrelated'))

const portraitDatasets = [
  {
    id: 'portrait-public',
    name: '客户画像',
    taskId: null,
    columns: portraitColumns,
  },
  {
    id: 'portrait-task',
    name: '客户画像',
    taskId: activeTaskId,
    columns: portraitColumns,
  },
  {
    id: 'portrait-partial',
    name: '客户画像',
    taskId: activeTaskId,
    columns: [{ name: '客户号' }],
  },
]
const rankedPortrait = rankLookupCandidates(
  portraitDatasets,
  'portrait',
  activeTaskId,
)
assert.deepEqual(
  rankedPortrait.map((candidate) => candidate.id),
  ['portrait-task', 'portrait-public', 'portrait-partial'],
)
assert.equal(rankedPortrait[0].usable, true)
assert.equal(rankedPortrait[2].usable, false)
assert.equal(rankedPortrait[2].score, 1)
assert.deepEqual(rankedPortrait[2].missingColumns, ['客户基础画像'])

const bothSql = generateLookupSql({
  listColumns: listColumnsBoth,
  portraitColumns,
  scope: 'both',
  includeMissingMarker: true,
})
assert.ok(bothSql.startsWith('WITH\n'))
assert.ok(bothSql.includes('UNION'))
assert.ok(bothSql.includes('SELECT DISTINCT TRIM(CAST("投保人客户号" AS VARCHAR))'))
assert.ok(bothSql.includes('SELECT DISTINCT TRIM(CAST("被保人客户号" AS VARCHAR))'))
assert.ok(bothSql.includes('LEFT JOIN ranked'))
assert.ok(bothSql.includes('ROW_NUMBER() OVER ('))
assert.ok(
  bothSql.includes(
    'TRY_CAST("画像生成时间" AS TIMESTAMP) DESC NULLS LAST',
  ),
)
assert.ok(bothSql.includes('TRIM(CAST("客户基础画像" AS VARCHAR)) ASC'))
assert.ok(bothSql.includes("<> ''"))
assert.ok(bothSql.includes('ORDER BY ids."客户号"'))
assert.ok(bothSql.includes('缺失画像'))
assert.ok(!/\blike\b/i.test(bothSql))
assert.ok(!bothSql.includes('--'))
assert.ok(!bothSql.includes('/*'))
assert.ok(!bothSql.includes(';'))

const noMarkerSql = generateLookupSql({
  listColumns: listColumnsBoth,
  portraitColumns,
  scope: 'applicant',
  includeMissingMarker: false,
})
assert.ok(noMarkerSql.includes('"投保人客户号"'))
assert.ok(!noMarkerSql.includes('"被保人客户号"'))
assert.ok(!noMarkerSql.includes('画像状态'))
assert.ok(!noMarkerSql.includes('缺失画像'))
assert.ok(!/union/i.test(noMarkerSql))

const insuredSql = generateLookupSql({
  listColumns: listColumnsBoth,
  portraitColumns,
  scope: 'insured',
})
assert.ok(insuredSql.includes('"被保人客户号"'))
assert.ok(!insuredSql.includes('"投保人客户号"'))

const noTimeSql = generateLookupSql({
  listColumns: listColumnsApplicant,
  portraitColumns: portraitColumnsNoTime,
  scope: 'applicant',
})
assert.ok(!noTimeSql.includes('画像生成时间'))
assert.ok(!noTimeSql.includes('TRY_CAST'))
assert.ok(noTimeSql.includes('TRIM(CAST("客户基础画像" AS VARCHAR)) ASC'))
assert.ok(noTimeSql.includes('LEFT JOIN ranked'))

assert.throws(
  () =>
    generateLookupSql({
      listColumns: listColumnsApplicant,
      portraitColumns,
      scope: 'insured',
    }),
  /被保人客户号/,
)
assert.throws(
  () =>
    generateLookupSql({
      listColumns: listColumnsBoth,
      portraitColumns: [{ name: '客户号' }],
      scope: 'applicant',
    }),
  /客户基础画像/,
)

const baseQuestion = '按客户统计画像'
assert.equal(composeQuestionWithAliasNotes(baseQuestion, []), baseQuestion)
assert.equal(
  composeQuestionWithAliasNotes(baseQuestion, [
    { alias: 'dataset_0', note: '   ' },
  ]),
  baseQuestion,
)
const notedQuestion = composeQuestionWithAliasNotes(baseQuestion, [
  { alias: 'dataset_0', note: ' 名单表，投保人客户号是主客户 ' },
  { alias: 'dataset_1', note: '' },
])
assert.ok(notedQuestion.startsWith(`${baseQuestion}\n\n`))
assert.ok(notedQuestion.includes('dataset_0：名单表，投保人客户号是主客户'))
assert.ok(!notedQuestion.includes('dataset_1'))
assert.equal(shortDatasetId('1234567890abcdef'), '12345678…')
assert.equal(shortDatasetId('short'), 'short')

console.log('listLookup helper tests passed')

import { useMemo, useState } from 'react'
import { OverlayShell } from './OverlayShell'

interface ManualTopic {
  id: string
  title: string
  keywords: string
  summary: string
  points: string[]
  note?: string
}

const TOPICS: ManualTopic[] = [
  {
    id: 'task-resource',
    title: '任务管理与资源库',
    keywords: '任务 资源库 范围 公共 归属 切换 工作台 perspective',
    summary:
      '顶部两个视角分工不同：任务管理负责围绕一个工作范围开展导入、查询与 AI 分析；资源库是跨全部任务的全局数据集目录。',
    points: [
      '任务管理包含“导入数据、任务总览、查询分析、AI 分析”。当前任务范围显示公共数据、当前任务自有数据，以及引用到当前任务的数据集。',
      '任务总览列出全部命名任务及关联数据集数量，可创建、打开任务，查看任务自有、任务引用与公共可见数据集，并添加或移除复用引用。',
      '公共范围不是某个任务：公共归属或公共引用的数据集对所有任务可见。切换任务范围会清空旧的选择与查询结果。',
      '资源库展示所有任务的数据集，可按名称、来源文件、工作表或 ID 搜索，查看“文件 → 工作表 → 数据集”的来源链路、归属任务与引用任务。',
    ],
  },
  {
    id: 'reuse',
    title: '复用与引用（不复制数据）',
    keywords:
      '复用 引用 链接 归属 公共引用 任务引用 移除 不复制 不移动 link reference',
    summary:
      '复用通过“引用”实现：同一份 Parquet 数据集可以被多个任务看到，但不会复制或移动原始文件。',
    points: [
      '数据集只有一个归属范围（公共或某个任务）；复用引用是额外的可见范围，不改变归属。',
      '任务引用只让指定任务可见；公共引用让所有任务可见，影响范围更大，界面会在添加或移除公共引用前再次确认。',
      '在任务总览或资源库详情中可以选择目标任务并添加引用；移除引用不会删除数据集，也不会改变它的归属或其他引用。',
      '变更归属同样不会复制或移动 Parquet，已有引用保持不变；把数据集改为公共归属前也会要求确认，避免误操作。',
    ],
  },
  {
    id: 'upload',
    title: '上传、命名规则与重名提示',
    keywords:
      '上传 xlsx 命名 名称 冲突 重名 同名 全局唯一 NFKC 全半角 大小写 建议名称 历史 遗留 ID 表头 重复 覆盖 导入失败',
    summary:
      '仅支持 .xlsx，首行作为表头，单文件导入一次导入一个工作表。单文件默认数据集名称为“文件名-工作表名”，可在提交前修改。',
    points: [
      '新数据集名称必须全局唯一：Excel 导入与 SQL 保存结果共用同一名称空间，覆盖所有任务、排队或处理中的任务以及批量队列；比较时去除首尾空白、做 NFKC 全半角规范化并忽略大小写。重名会被拒绝，并给出建议名称。',
      '只有历史遗留的同名数据集仍可共存，不会互相覆盖；请以 UUID/ID 区分，列表显示短 ID，详情显示完整 ID。',
      '允许再次导入同一来源文件：界面会提示已有导入记录，但不会覆盖旧数据集；请为新的数据集选择不同的唯一名称或使用建议名称。',
      '工作表内出现空表头或重复表头时，导入会被拒绝；请先在 Excel 中修正表头再上传。',
      '导入失败不会发布半成品数据集；上传文件在成功导入后删除，失败时保留上传，可在同一上传上调整字段类型后重试。',
    ],
  },
  {
    id: 'batch',
    title: '批量导入：只取首个工作表',
    keywords:
      '批量 导入 首个 第一个 工作表 sheet 队列 自动 默认类型 非xlsx 名称 唯一 建议名称',
    summary:
      '批量导入会把多个 .xlsx 文件加入队列依次处理，每个文件只导入第一个工作表，使用首行表头和推断的字段类型。',
    points: [
      '批量模式不会弹出工作表选择，也不能逐列调整字段类型；每个文件只导入第一个工作表。加入队列时名称先显示为文件名（不含 .xlsx），实际导入时未手动改名的条目按“文件名-工作表名”生成默认名称。',
      '导入前可逐个修改数据集名称，手动填写的名称会保留到提交；名称为空、与现有数据集（含其他任务）或队列重名时会被阻止，请改为唯一名称或使用建议名称。',
      '未手动改名的条目若默认名称在解析首个工作表后冲突，会自动改用唯一名称并提示。',
      '需要选择其他工作表或逐列调整字段类型时，请使用单文件导入流程。',
      '非 .xlsx 文件会被忽略；某个文件失败不影响其他文件继续处理。批量导入默认归属到当前任务范围（未选择任务时为公共范围），导入前请确认顶部“当前任务范围”。',
    ],
  },
  {
    id: 'sources',
    title: '数据来源、SQL 结果与源文件指纹',
    keywords:
      '来源 链路 文件 工作表 指纹 SHA-256 sha256 旧数据 兼容 SQL 结果 历史 同名 ID',
    summary:
      '每个数据集都会展示来源链路。通过查询页“保存结果”生成的数据集标记为“SQL 结果”，与 Excel 上传区分。',
    points: [
      'Excel 上传数据集展示“源文件 → 工作表 → 数据集”的来源链路；SQL 结果展示“SQL 结果 → 数据集”，并标记为“SQL 结果 · 非 Excel 上传”。',
      '只有新的 Excel 导入会记录源文件 SHA-256 指纹：资源库详情显示短指纹，鼠标悬停可查看完整值。',
      '旧数据集与 SQL 结果不记录源文件指纹，会显示“未记录”，不影响查看与查询。',
      '新数据集名称全局唯一；只有历史遗留的同名数据集仍通过 ID 区分，详情显示完整 ID，列表显示短 ID。',
    ],
  },
  {
    id: 'sql',
    title: 'SQL 查询与结果保存',
    keywords:
      'SQL 查询 SELECT WITH 只读 分页 超时 截断 dataset_0 别名 保存结果 自然语言 名称 唯一 重名',
    summary:
      '查询页把选中的数据按顺序映射为 dataset_0、dataset_1…，在本地 DuckDB 中执行只读查询。',
    points: [
      '只允许单条 SELECT 或 WITH 查询；拒绝多语句、-- 与 /* */ 注释、DDL/DML、ATTACH、PRAGMA、SET、扩展加载与外部文件/网络函数。',
      '支持服务端分页、结果行数上限与超时中断；被截断时会明确提示。',
      '“保存结果”会把完整查询结果写成新的本地 Parquet 数据集，可指定归属任务或公共范围；名称同样要求全局唯一（规则与 Excel 导入一致），重名会被拒绝且不会覆盖已有数据集；资源库中标记为“SQL 结果”，不记录源文件指纹。',
      '自然语言生成 SQL 只会把草稿填入编辑器，不会自动执行；请人工检查后再点击“运行查询”。',
    ],
  },
  {
    id: 'reports',
    title: 'AI 分析与人员特征报告',
    keywords:
      'AI 分析 报告 人员特征 策略 关键词 去重 聚合 证据 局限 Markdown 报告',
    summary:
      'AI 分析包含“人员特征报告”和“通用聚合解读”。本地报告与证据计算无需 API Key，模型只负责文字解读。',
    points: [
      '人员特征报告：选择数据集、可选人员键与文本字段，配置可跨任务复用的关键词策略；本地计算总行数、去重人数、信号人数/占比、缺失字段与重复行折叠等证据。',
      '不配置模型也可生成本地证据与 Markdown；配置模型后可基于本地聚合证据生成综合解读并下载 Markdown。',
      '模型撰写的文字与个别结论不属于证据；证据仅为页面展示的本地聚合统计，需人工核验。AI 分析不会生成或执行 SQL，也不会读取聚合证据之外的数据。',
    ],
  },
  {
    id: 'storage',
    title: '本地存储与数据目录',
    keywords:
      '存储 Parquet metadata 目录 路径 data_home 设置 重启 暂存 清理 本地 绝对路径',
    summary:
      '数据集以 Parquet 文件与 metadata.json 持久保存在本机；默认位于 data_home/datasets，可在“系统设置 → 存储”中选择新的基础目录。',
    points: [
      '在“系统设置 → 存储”填写基础目录的绝对路径（支持 ~ 展开）后，之后的新导入与新 SQL 保存结果会写入该目录下的 K1-Data/datasets/<uuid>/；应用只创建和使用 K1-Data 专用子目录。',
      '切换存储位置、恢复默认或重启都不会移动或删除旧数据；应用启动时会扫描所有已知数据集位置。',
      '应用只清理自己的暂存目录（staging 与 K1-Data/.staging），不会清理用户目录中的其他文件。',
      '这是本地单用户工具，没有登录与多租户隔离；请不要把服务直接暴露到不可信网络。',
    ],
  },
  {
    id: 'deepseek',
    title: 'DeepSeek 与模型配置',
    keywords:
      'DeepSeek MiniMax 模型 API Key 提供方 系统设置 OpenAI 兼容 隐私 预览 发送 HTTPS localhost',
    summary:
      '在“系统设置 → AI 工具”可以配置 DeepSeek、MiniMax 或自定义 OpenAI 兼容提供方；同一份配置用于自然语言生成 SQL、AI 分析与人员报告。',
    points: [
      'DeepSeek 预设使用 https://api.deepseek.com 与 deepseek-flash 模型；也可配置 MiniMax 预设或自定义 OpenAI 兼容 Base URL 与模型名称，接口仅支持 HTTPS 或本机 localhost HTTP。',
      'API Key 只写不回显，保存在项目与 iCloud 之外的本地私有目录（仅当前用户可读写）；界面覆盖不会改写 config/models.local.toml，停用或清除覆盖会恢复 TOML 配置；更改接口地址时必须重新输入 API Key。',
      '发送前可预览将提交给模型的内容：NL-to-SQL 仅发送问题、dataset_N 合成别名、字段名与 DuckDB 类型；AI 分析/报告仅发送问题与本地聚合统计证据。不发送原始数据行、姓名、联系方式、数据集名称、来源文件名、工作表名或查询结果。',
      '未配置或禁用模型时，上传、导入、手工 SQL、本地报告与 Markdown 下载照常工作；保存设置本身不会调用模型，只有主动预览或生成时才会发起网络请求。',
    ],
  },
]

interface ManualDrawerProps {
  onClose: () => void
}

export function ManualDrawer({ onClose }: ManualDrawerProps) {
  const [query, setQuery] = useState('')
  const needle = query.trim().toLowerCase()

  const filteredTopics = useMemo(() => {
    if (!needle) return TOPICS
    return TOPICS.filter((topic) => {
      const haystack = [
        topic.title,
        topic.summary,
        topic.keywords,
        ...topic.points,
        topic.note ?? '',
      ]
        .join('\n')
        .toLowerCase()
      return haystack.includes(needle)
    })
  }, [needle])

  return (
    <OverlayShell
      label="使用说明"
      placement="right"
      panelClassName="g-overlay-drawer"
      onClose={onClose}
    >
      <div className="g-overlay-head">
        <div className="g-overlay-title">
          <p className="eyebrow">帮助</p>
          <strong>使用说明</strong>
          <span className="muted">任务、资源库、导入、查询、报告、存储与模型配置</span>
        </div>
        <button
          type="button"
          className="g-overlay-close"
          onClick={onClose}
          aria-label="关闭使用说明"
        >
          关闭 <span aria-hidden="true">✕</span>
        </button>
      </div>

      <div className="g-manual-searchbar">
        <input
          type="search"
          className="g-search-input"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="搜索说明：任务、复用、重名、批量、SQL、报告、DeepSeek…"
          aria-label="搜索使用说明"
          data-autofocus
        />
        {query && (
          <button
            type="button"
            className="button ghost small"
            onClick={() => setQuery('')}
          >
            清除
          </button>
        )}
        <span className="g-manual-count muted">
          {needle
            ? `匹配 ${filteredTopics.length} / ${TOPICS.length} 个主题`
            : `共 ${TOPICS.length} 个主题`}
        </span>
      </div>

      <div className="g-overlay-body g-manual-body">
        {filteredTopics.length === 0 ? (
          <div className="g-manual-empty">
            <strong>没有找到相关说明</strong>
            <p className="muted">
              尝试搜索“任务”“引用”“重名”“批量”“SQL”“报告”“存储”或“DeepSeek”。
            </p>
            <button
              type="button"
              className="button ghost small"
              onClick={() => setQuery('')}
            >
              显示全部主题
            </button>
          </div>
        ) : (
          filteredTopics.map((topic, index) => (
            <section className="g-manual-topic" key={topic.id}>
              <div className="g-manual-topic-head">
                <span className="g-manual-index" aria-hidden="true">
                  {String(index + 1).padStart(2, '0')}
                </span>
                <h3>{topic.title}</h3>
              </div>
              <p className="g-manual-summary">{topic.summary}</p>
              <ul>
                {topic.points.map((point) => (
                  <li key={point}>{point}</li>
                ))}
              </ul>
              {topic.note && <p className="g-manual-note">{topic.note}</p>}
            </section>
          ))
        )}
      </div>

      <div className="g-manual-footer">
        <span>提示：按 Esc 或点击左侧空白处关闭本面板</span>
      </div>
    </OverlayShell>
  )
}

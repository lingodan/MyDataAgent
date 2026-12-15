import { useState } from 'react'
import type { DatasetMetadata, TaskInfo } from '../types'
import { AggregateAnalysisPanel } from './AggregateAnalysisPanel'
import { PersonReportView } from './PersonReportView'

interface AnalysisViewProps {
  datasets: DatasetMetadata[]
  tasks: TaskInfo[]
  activeTaskId: string | null
  focusDatasetId: string | null
  onGoImport: () => void
  onGoSettings: () => void
}

export function AnalysisView({
  datasets,
  tasks,
  activeTaskId,
  focusDatasetId,
  onGoImport,
  onGoSettings,
}: AnalysisViewProps) {
  const [mode, setMode] = useState<'report' | 'aggregate'>('report')

  return (
    <div className="analysis-view">
      <div className="analysis-mode-switch" role="tablist" aria-label="AI 分析模式">
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'report'}
          className={`mode-tab${mode === 'report' ? ' active' : ''}`}
          onClick={() => setMode('report')}
        >
          人员特征报告
          <small>可复用策略、去重信号与 Markdown</small>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'aggregate'}
          className={`mode-tab${mode === 'aggregate' ? ' active' : ''}`}
          onClick={() => setMode('aggregate')}
        >
          通用聚合解读（原功能）
          <small>数据集完整度与数值摘要</small>
        </button>
      </div>
      <div hidden={mode !== 'report'}>
        <PersonReportView
          datasets={datasets}
          tasks={tasks}
          activeTaskId={activeTaskId}
          focusDatasetId={focusDatasetId}
          onGoImport={onGoImport}
          onGoSettings={onGoSettings}
        />
      </div>
      <div hidden={mode !== 'aggregate'}>
        <AggregateAnalysisPanel
          datasets={datasets}
          tasks={tasks}
          activeTaskId={activeTaskId}
          onGoImport={onGoImport}
          onGoSettings={onGoSettings}
        />
      </div>
    </div>
  )
}

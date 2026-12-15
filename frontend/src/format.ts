import { ApiError } from './api'
import type { ColumnType, DatasetMetadata, ImportState, TaskInfo } from './types'

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let index = 0
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024
    index += 1
  }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[index]}`
}

export function formatDate(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date)
}

export function formatNumber(value: number): string {
  return new Intl.NumberFormat('zh-CN').format(value)
}

export function formatDuration(milliseconds: number): string {
  if (!Number.isFinite(milliseconds)) return '-'
  if (milliseconds < 1000) return `${Math.max(0, Math.round(milliseconds))} ms`
  return `${(milliseconds / 1000).toFixed(2)} s`
}

export function statusLabel(status: ImportState): string {
  return {
    queued: '排队中',
    running: '转换中',
    succeeded: '已完成',
    failed: '失败',
  }[status]
}

export function typeLabel(type: ColumnType | string): string {
  const labels: Record<string, string> = {
    text: '文本',
    integer: '整数',
    decimal: '金额',
    date: '日期',
  }
  return labels[type] ?? type
}

export function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    const parts: string[] = [error.message]
    if (error.cell) {
      parts.push(`单元格 ${error.cell}`)
    }
    if (error.row != null && error.column != null) {
      parts.push(`第 ${error.row} 行，第 ${error.column} 列`)
    }
    return parts.join(' · ')
  }
  if (error instanceof TypeError) {
    return '网络请求失败，请确认后端服务已启动'
  }
  if (error instanceof Error) return error.message
  return String(error)
}

export function shortId(id: string): string {
  return id.length > 12 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id
}

export function scopeLabel(taskId: string | null, tasks: TaskInfo[]): string {
  if (!taskId) return '公共'
  const task = tasks.find((item) => item.id === taskId)
  return task ? `任务：${task.name}` : '未知任务'
}

export function isDatasetVisible(
  dataset: DatasetMetadata,
  activeTaskId: string | null,
): boolean {
  if (dataset.taskId === null) return true
  if (activeTaskId && dataset.taskId === activeTaskId) return true
  if (dataset.linkedPublic) return true
  if (activeTaskId && (dataset.linkedTaskIds ?? []).includes(activeTaskId)) {
    return true
  }
  return false
}

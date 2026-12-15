import type { CellValue, ColumnInfo } from '../types'

interface DataTableProps {
  columns: ColumnInfo[]
  rows: CellValue[][]
  emptyText?: string
  maxHeight?: number
  compact?: boolean
}

function isNumeric(type: string): boolean {
  return /INT|DECIMAL|DOUBLE|FLOAT|REAL|HUGEINT|UBIGINT|UINTEGER/i.test(type)
}

function renderCell(value: CellValue) {
  if (value === null || value === undefined) {
    return <span className="cell-null">NULL</span>
  }
  if (typeof value === 'boolean') {
    return <span className="cell-bool">{value ? 'true' : 'false'}</span>
  }
  if (typeof value === 'string' && value === '') {
    return <span className="cell-null">空字符串</span>
  }
  return <span title={String(value)}>{String(value)}</span>
}

export function DataTable({
  columns,
  rows,
  emptyText = '暂无数据',
  maxHeight = 420,
  compact = false,
}: DataTableProps) {
  if (columns.length === 0 && rows.length === 0) {
    return <div className="table-empty">{emptyText}</div>
  }

  return (
    <div
      className={`table-wrap${compact ? ' table-compact' : ''}`}
      style={{ maxHeight }}
    >
      <table>
        <thead>
          <tr>
            {columns.map((column, index) => (
              <th key={`${column.name}-${index}`}>
                <span className="th-name">{column.name}</span>
                <span className="th-type">{column.type}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={Math.max(1, columns.length)} className="table-empty-cell">
                {emptyText}
              </td>
            </tr>
          ) : (
            rows.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {columns.map((column, columnIndex) => (
                  <td
                    key={`${rowIndex}-${columnIndex}`}
                    className={isNumeric(column.type) ? 'cell-numeric' : undefined}
                  >
                    {renderCell(row[columnIndex] ?? null)}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  )
}

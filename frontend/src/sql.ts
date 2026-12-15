const KEYWORDS = new Set([
  'SELECT',
  'DISTINCT',
  'FROM',
  'WHERE',
  'AND',
  'OR',
  'NOT',
  'NULL',
  'IS',
  'IN',
  'LIKE',
  'BETWEEN',
  'AS',
  'ON',
  'USING',
  'JOIN',
  'LEFT',
  'RIGHT',
  'INNER',
  'OUTER',
  'FULL',
  'CROSS',
  'GROUP',
  'BY',
  'ORDER',
  'ASC',
  'DESC',
  'HAVING',
  'LIMIT',
  'OFFSET',
  'UNION',
  'ALL',
  'INTERSECT',
  'EXCEPT',
  'WITH',
  'CASE',
  'WHEN',
  'THEN',
  'ELSE',
  'END',
  'CAST',
  'COUNT',
  'SUM',
  'AVG',
  'MIN',
  'MAX',
  'TRUE',
  'FALSE',
  'DATE',
  'TIMESTAMP',
])

const CLAUSE_START = new Set([
  'SELECT',
  'FROM',
  'WHERE',
  'GROUP',
  'ORDER',
  'HAVING',
  'LIMIT',
  'OFFSET',
  'UNION',
  'INTERSECT',
  'EXCEPT',
  'LEFT',
  'RIGHT',
  'INNER',
  'FULL',
  'OUTER',
  'CROSS',
  'JOIN',
])

const JOIN_PREFIXES = new Set(['LEFT', 'RIGHT', 'INNER', 'FULL', 'OUTER', 'CROSS'])
const RESERVED_ALIASES = new Set([
  ...KEYWORDS,
  'ON',
  'WHERE',
  'JOIN',
  'GROUP',
  'ORDER',
  'LIMIT',
  'OFFSET',
  'HAVING',
  'UNION',
])

export function quoteIdentifier(name: string): string {
  return `"${name.replace(/"/g, '""')}"`
}

export function qualifiedColumn(alias: string, name: string): string {
  return `${quoteIdentifier(alias)}.${quoteIdentifier(name)}`
}

export function parseDatasetAliases(sql: string): Map<string, number> {
  const aliases = new Map<string, number>()
  const pattern =
    /\b(?:from|join)\s+dataset_(\d+)(?:\s+(?:as\s+)?("([^"]+)"|[A-Za-z_][A-Za-z0-9_]*))?/gi
  let match: RegExpExecArray | null
  while ((match = pattern.exec(sql)) !== null) {
    const index = Number(match[1])
    if (!Number.isInteger(index)) continue
    aliases.set(`dataset_${index}`, index)
    const rawAlias = match[3] ?? match[2]
    if (!rawAlias) continue
    const alias = rawAlias.replace(/^"|"$/g, '')
    if (match[2]?.startsWith('"') || !RESERVED_ALIASES.has(alias.toUpperCase())) {
      aliases.set(alias.toLowerCase(), index)
    }
  }
  return aliases
}

export interface AliasContext {
  alias: string
  prefix: string
  prefixStart: number
  end: number
}

export function aliasContextAt(sql: string, cursor: number): AliasContext | null {
  const before = sql.slice(0, cursor)
  const match = before.match(
    /(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*|dataset_\d+))\.([A-Za-z0-9_\u4e00-\u9fff]*)$/,
  )
  if (!match) return null
  const rawAlias = match[1] !== undefined ? `"${match[1]}"` : match[2]
  const alias = match[1] ?? match[2]
  const prefix = match[3] ?? ''
  const matchStart = before.length - match[0].length
  const prefixStart = matchStart + rawAlias.length + 1
  return { alias, prefix, prefixStart, end: cursor }
}

type TokenKind = 'word' | 'number' | 'string' | 'quoted' | 'punct' | 'operator' | 'comment'

interface Token {
  kind: TokenKind
  value: string
}

function tokenize(sql: string): Token[] {
  const tokens: Token[] = []
  let index = 0
  while (index < sql.length) {
    const char = sql[index]
    if (/\s/.test(char)) {
      index += 1
      continue
    }
    if (char === "'") {
      let end = index + 1
      let value = "'"
      while (end < sql.length) {
        value += sql[end]
        if (sql[end] === "'") {
          if (sql[end + 1] === "'") {
            value += "'"
            end += 2
            continue
          }
          end += 1
          break
        }
        end += 1
      }
      tokens.push({ kind: 'string', value })
      index = end
      continue
    }
    if (char === '"') {
      let end = index + 1
      let value = '"'
      while (end < sql.length) {
        value += sql[end]
        if (sql[end] === '"') {
          if (sql[end + 1] === '"') {
            value += '"'
            end += 2
            continue
          }
          end += 1
          break
        }
        end += 1
      }
      tokens.push({ kind: 'quoted', value })
      index = end
      continue
    }
    if ((char === '-' && sql[index + 1] === '-') || (char === '/' && sql[index + 1] === '*')) {
      if (char === '-' && sql[index + 1] === '-') {
        const end = sql.indexOf('\n', index)
        const stop = end === -1 ? sql.length : end
        tokens.push({ kind: 'comment', value: sql.slice(index, stop) })
        index = stop
      } else {
        const end = sql.indexOf('*/', index + 2)
        const stop = end === -1 ? sql.length : end + 2
        tokens.push({ kind: 'comment', value: sql.slice(index, stop) })
        index = stop
      }
      continue
    }
    if (/\d/.test(char) || (char === '.' && /\d/.test(sql[index + 1] ?? ''))) {
      const number = /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/.exec(sql.slice(index))
      if (number) {
        tokens.push({ kind: 'number', value: number[0] })
        index += number[0].length
        continue
      }
    }
    if ('(),.;'.includes(char)) {
      tokens.push({ kind: 'punct', value: char })
      index += 1
      continue
    }
    if ('+-*/%=<>!|:'.includes(char)) {
      const three = sql.slice(index, index + 3)
      const two = sql.slice(index, index + 2)
      if (three === '->>') {
        tokens.push({ kind: 'operator', value: three })
        index += 3
      } else if (
        ['<=', '>=', '<>', '!=', '||', '::', '->', '//', '**', '<<', '>>'].includes(two)
      ) {
        tokens.push({ kind: 'operator', value: two })
        index += 2
      } else {
        tokens.push({ kind: 'operator', value: char })
        index += 1
      }
      continue
    }
    let end = index
    while (
      end < sql.length &&
      !/[\s(),.;'"+*/%=<>!|:\-]/.test(sql[end])
    ) {
      end += 1
    }
    if (end === index) end += 1
    tokens.push({ kind: 'word', value: sql.slice(index, end) })
    index = end
  }
  return tokens
}

function normalizeWord(word: string): string {
  const upper = word.toUpperCase()
  return KEYWORDS.has(upper) ? upper : word
}

export function formatSql(sql: string): string {
  const tokens = tokenize(sql)
  if (tokens.length === 0) return ''
  let output = ''
  let depth = 0
  let lastToken: Token | null = null
  let lastWord = ''

  const endsWithNewline = () => output.endsWith('\n')
  const trimLine = () => {
    output = output.replace(/[ \t]+$/g, '')
  }
  const newline = () => {
    trimLine()
    while (output.endsWith('\n\n')) output = output.slice(0, -1)
    if (!endsWithNewline() && output.length > 0) output += '\n'
  }
  const append = (text: string) => {
    output += text
  }

  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i]
    let value = token.value
    if (token.kind === 'word') {
      value = normalizeWord(token.value)
    }
    if (token.kind === 'comment') {
      newline()
      append(value)
      newline()
      lastToken = token
      lastWord = ''
      continue
    }
    if (token.kind === 'word' && token.value.toUpperCase() === 'SELECT' && depth > 0) {
      // Keep nested subqueries compact but readable.
    } else if (token.kind === 'word' && CLAUSE_START.has(value)) {
      if (depth === 0) {
        if (value === 'JOIN' && JOIN_PREFIXES.has(lastWord)) {
          append(' ')
        } else if (value === 'SELECT' && lastWord === 'UNION') {
          newline()
        } else if (output.length > 0 && !endsWithNewline()) {
          newline()
        }
      }
    }

    if (value === '(') {
      const prevValue = lastToken?.value.toUpperCase() ?? ''
      const needsSpace =
        lastToken !== null &&
        lastToken.kind === 'word' &&
        ['FROM', 'WHERE', 'ON', 'AND', 'OR', 'IN', 'AS', 'SELECT', 'JOIN', 'BY'].includes(
          prevValue,
        )
      if (needsSpace && !endsWithNewline() && !output.endsWith(' ')) append(' ')
      append('(')
      depth += 1
    } else if (value === ')') {
      trimLine()
      append(')')
      depth = Math.max(0, depth - 1)
    } else if (value === ',') {
      trimLine()
      append(',')
      append(' ')
    } else if (value === '.') {
      trimLine()
      append('.')
    } else if (value === ';') {
      trimLine()
      append(';')
    } else if (value === '::') {
      trimLine()
      append('::')
    } else if (
      token.kind === 'operator' &&
      ['=', '<', '>', '<=', '>=', '<>', '!=', '+', '-', '||', '->>', '->', '//', '**'].includes(
        value,
      )
    ) {
      if (!endsWithNewline() && !output.endsWith(' ') && !output.endsWith('(')) append(' ')
      append(value)
      append(' ')
    } else if (value === '*') {
      const prevValue = lastToken?.value ?? ''
      if (prevValue === '(' || prevValue === '.' || depth > 0) {
        append('*')
      } else {
        if (!endsWithNewline() && !output.endsWith(' ') && !output.endsWith('(')) append(' ')
        append('*')
      }
    } else {
      const noSpaceBefore =
        lastToken === null ||
        endsWithNewline() ||
        output.endsWith(' ') ||
        output.endsWith('(') ||
        output.endsWith('.') ||
        output.endsWith('::')
      if (!noSpaceBefore) {
        const prevValue = lastToken?.value ?? ''
        if (prevValue !== '(' && prevValue !== '.' && prevValue !== '::') {
          append(' ')
        }
      }
      append(value)
      if (value === ',') append(' ')
    }

    if (token.kind === 'word') {
      lastWord = value
    } else {
      lastWord = ''
    }
    lastToken = { kind: token.kind, value }
  }
  return output
    .split('\n')
    .map((line) => line.replace(/[ \t]+$/g, ''))
    .join('\n')
    .replace(/\n{2,}/g, '\n')
    .trim()
}

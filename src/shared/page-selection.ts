/** Shared, fail-closed selection of original document pages (one based in UI). */
export class PageSelectionError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'PageSelectionError'
  }
}

export interface PageRange { start: number; end: number }
export type PageFilter = 'all' | 'odd' | 'even'
const MAX_PAGE = 2147483647

export function parsePageRange(value: unknown): PageRange[] | null {
  if (value === undefined || value === null) return null
  if (typeof value !== 'string') throw new PageSelectionError('页码范围必须是文本，例如 1-3,5')
  const text = value.trim().replace(/，/g, ',')
  if (!text) return null
  if (text.length > 4096) throw new PageSelectionError('页码范围过长')
  const parts = text.split(',')
  if (parts.length > 128) throw new PageSelectionError('页码范围最多支持 128 段')
  const ranges = parts.map(part => {
    const match = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(part)
    if (!match) throw new PageSelectionError('页码格式无效，请使用 1-3,5，不要留空段')
    const start = Number(match[1])
    const end = Number(match[2] ?? match[1])
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 1 || end > MAX_PAGE) {
      throw new PageSelectionError('页码必须是从 1 开始的有效整数')
    }
    if (start > end) throw new PageSelectionError('页码范围起始页不能大于结束页')
    return { start, end }
  }).sort((a, b) => a.start - b.start || a.end - b.end)
  const merged: PageRange[] = []
  for (const range of ranges) {
    const previous = merged[merged.length - 1]
    if (previous && range.start <= previous.end + 1) previous.end = Math.max(previous.end, range.end)
    else merged.push({ ...range })
  }
  return merged
}

export function parsePageFilter(value: unknown): PageFilter {
  if (value === undefined || value === null || value === '') return 'all'
  if (typeof value !== 'string') throw new PageSelectionError('页面筛选必须是全部、奇数页或偶数页')
  const filter = value.trim().toLowerCase()
  if (filter !== 'all' && filter !== 'odd' && filter !== 'even') {
    throw new PageSelectionError('页面筛选必须是全部、奇数页或偶数页')
  }
  return filter
}

export function validatePageSelection(pageRange: unknown, pageFilter: unknown): void {
  parsePageRange(pageRange)
  parsePageFilter(pageFilter)
}

/** Zero-based indices in source-document order, never an all-pages fallback. */
export function selectPageIndices(pageRange: unknown, pageFilter: unknown, totalPages: number): number[] {
  const ranges = parsePageRange(pageRange)
  const filter = parsePageFilter(pageFilter)
  if (!Number.isSafeInteger(totalPages) || totalPages < 1 || totalPages > 100000) {
    throw new PageSelectionError('文档页数无效或超过支持的 100000 页')
  }
  if (ranges?.some(range => range.end > totalPages)) {
    throw new PageSelectionError(`页码超出文档范围，该文件只有 ${totalPages} 页`)
  }
  const selected: number[] = []
  let cursor = 0
  for (let page = 1; page <= totalPages; page++) {
    if (ranges) {
      while (cursor < ranges.length && ranges[cursor].end < page) cursor++
      if (cursor >= ranges.length || page < ranges[cursor].start) continue
    }
    if (filter === 'odd' && page % 2 === 0) continue
    if (filter === 'even' && page % 2 !== 0) continue
    selected.push(page - 1)
  }
  if (selected.length === 0) throw new PageSelectionError('页码范围与奇偶页筛选后没有可打印页面')
  return selected
}

/** Canonical one-based ranges for history/reprint, including odd/even selection. */
export function formatSelectedPages(indices: number[]): string {
  const ranges: string[] = []
  for (let i = 0; i < indices.length;) {
    const start = indices[i] + 1
    let end = start
    while (i + 1 < indices.length && indices[i + 1] === end) { i++; end++ }
    ranges.push(start === end ? String(start) : `${start}-${end}`)
    i++
  }
  return ranges.join(',')
}

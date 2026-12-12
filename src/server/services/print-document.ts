import { PDFDocument } from 'pdf-lib'
import {
  PageSelectionError, parsePageRange, parsePageFilter,
  selectPageIndices, formatSelectedPages,
} from '../../shared/page-selection'

export interface PreparedPrintDocument {
  data: Buffer
  mimeType: string
  resolvedPageRange: string | null
  sourcePageCount?: number
  selectedPageCount?: number
}

/** Physically select PDF pages before submission; never trust a driver to filter.
 * Original uploads remain unchanged, and CUPS never receives a second page filter.
 */
export async function preparePrintDocument(
  data: Buffer,
  mimeType: string,
  pageRange: unknown,
  pageFilter: unknown,
): Promise<PreparedPrintDocument> {
  const ranges = parsePageRange(pageRange)
  const filter = parsePageFilter(pageFilter)
  if (ranges === null && filter === 'all') return { data, mimeType, resolvedPageRange: null }

  if (mimeType === 'image/jpeg' || mimeType === 'image/png') {
    const selected = selectPageIndices(pageRange, pageFilter, 1)
    return { data, mimeType, resolvedPageRange: formatSelectedPages(selected), sourcePageCount: 1, selectedPageCount: 1 }
  }
  if (mimeType !== 'application/pdf') {
    throw new PageSelectionError('该文件格式不支持页码筛选，请先转换为 PDF')
  }

  let source: PDFDocument
  try {
    source = await PDFDocument.load(data)
  } catch {
    throw new PageSelectionError('无法读取 PDF 页码；请检查文件是否损坏或受密码保护')
  }
  const total = source.getPageCount()
  const indices = selectPageIndices(pageRange, pageFilter, total)
  const info = { mimeType, resolvedPageRange: formatSelectedPages(indices), sourcePageCount: total, selectedPageCount: indices.length }
  if (indices.length === total) return { ...info, data }

  try {
    const output = await PDFDocument.create()
    const pages = await output.copyPages(source, indices)
    for (const page of pages) output.addPage(page)
    const selected = Buffer.from(await output.save())
    return { ...info, data: selected }
  } catch {
    throw new PageSelectionError('PDF 页面提取失败，未提交打印任务')
  }
}

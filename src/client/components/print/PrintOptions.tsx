import { FileText } from 'lucide-react'
import type { PrintOptions as PrintOptionsType } from '../../lib/types'
import {
  PAPER_SIZES,
  ORIENTATIONS,
  DUPLEX_OPTIONS,
  NUP_OPTIONS,
  PRINT_COLOR_MODES,
  PAGE_FILTER_OPTIONS,
} from '../../lib/constants'

/** Each file is submitted as a separate job, so round per document, not per batch.
 * Counts are already selected using original page numbers by the shared helper.
 * Unknown counts cannot be replaced with a one-page guess.
 */
export function estimateSelectedSheets(
  pageCounts: ReadonlyArray<number | null>,
  options: Pick<PrintOptionsType, 'nup' | 'duplex' | 'copies'>,
): number | null {
  if (pageCounts.length === 0 || pageCounts.some(count => count === null || !Number.isInteger(count) || count < 1)) return null
  if (![1, 2, 4].includes(options.nup) || !Number.isInteger(options.copies) || options.copies < 1) return null
  return pageCounts.reduce<number>((total, count) => {
    const printedSides = Math.ceil(count! / options.nup)
    const sheets = options.duplex === 'off' ? printedSides : Math.ceil(printedSides / 2)
    return total + sheets * options.copies
  }, 0)
}

export function PrintOptions({
  options,
  onChange,
  selectedPageCounts,
  selectionError,
  countingPages,
}: {
  options: PrintOptionsType
  onChange: (opts: PrintOptionsType) => void
  selectedPageCounts: ReadonlyArray<number | null>
  selectionError: string | null
  countingPages: boolean
}) {
  const update = <K extends keyof PrintOptionsType>(key: K, value: PrintOptionsType[K]) => {
    onChange({ ...options, [key]: value })
  }

  const sheets = selectionError ? null : estimateSelectedSheets(selectedPageCounts, options)
  const hasUnknownPageCount = selectedPageCounts.some(count => count === null)

  return (
    <div className="card space-y-4">
      <h3 className="font-semibold text-ink-700">打印设置</h3>

      <div className="lg:grid lg:grid-cols-2 lg:gap-4 space-y-4 lg:space-y-0">
      {/* 份数 */}
      <div>
        <label className="label">份数</label>
        <div className="flex items-center gap-3">
          <button
            className="btn-secondary !px-3 !py-1.5"
            onClick={() => update('copies', Math.max(1, options.copies - 1))}
          >
            -
          </button>
          <input
            type="number"
            min={1}
            max={99}
            value={options.copies}
            onChange={(e) => update('copies', Math.max(1, Math.min(99, Number(e.target.value) || 1)))}
            className="input w-16 text-center"
          />
          <button
            className="btn-secondary !px-3 !py-1.5"
            onClick={() => update('copies', Math.min(99, options.copies + 1))}
          >
            +
          </button>
        </div>
      </div>

      {/* 纸张大小 */}
      <div>
        <label className="label">纸张大小</label>
        <select
          className="select"
          value={options.paperSize}
          onChange={(e) => update('paperSize', e.target.value as PrintOptionsType['paperSize'])}
        >
          {PAPER_SIZES.map((s) => (
            <option key={s.value} value={s.value}>{s.label}</option>
          ))}
        </select>
      </div>

      </div>

      <div className="lg:grid lg:grid-cols-2 lg:gap-4 space-y-4 lg:space-y-0">
      {/* 方向 */}
      <div>
        <label className="label">方向</label>
        <div className="flex gap-2">
          {ORIENTATIONS.map((o) => (
            <button
              key={o.value}
              className={`btn flex-1 ${options.orientation === o.value ? 'bg-accent text-white' : 'bg-paper-100 text-ink-600'}`}
              onClick={() => update('orientation', o.value as PrintOptionsType['orientation'])}
            >
              {o.label}
            </button>
          ))}
        </div>
      </div>

      {/* 彩色/黑白 */}
      <div>
        <label className="label">色彩</label>
        <div className="flex gap-2">
          {PRINT_COLOR_MODES.map((m) => (
            <button
              key={m.value}
              className={`btn flex-1 ${options.colorMode === m.value ? 'bg-accent text-white' : 'bg-paper-100 text-ink-600'}`}
              onClick={() => update('colorMode', m.value as PrintOptionsType['colorMode'])}
            >
              {m.label}
            </button>
          ))}
        </div>
      </div>

      {/* 合并打印 */}
      <div>
        <label className="label">合并打印</label>
        <div className="flex gap-2">
          {NUP_OPTIONS.map((n) => (
            <button
              key={n.value}
              className={`btn flex-1 ${options.nup === n.value ? 'bg-accent text-white' : 'bg-paper-100 text-ink-600'}`}
              onClick={() => update('nup', n.value as PrintOptionsType['nup'])}
            >
              {n.label}
            </button>
          ))}
        </div>
      </div>

      {/* 页码范围 */}
      <div>
        <label className="label" htmlFor="print-page-range">页码范围</label>
        <input
          id="print-page-range"
          className="input"
          placeholder="全部页（或输入如 1-3,5）"
          value={options.pageRange}
          aria-invalid={Boolean(selectionError)}
          aria-describedby={`print-page-selection-help${selectionError ? ' print-page-selection-error' : ''}`}
          onChange={(e) => update('pageRange', e.target.value)}
        />
        <p id="print-page-selection-help" className="text-xs text-ink-400 mt-1">
          页码范围和奇偶筛选对每个文件分别生效，按原始页码取交集；不是所有文件合计后的页码。留空表示不限制页码范围。
        </p>
        {selectionError && (
          <p id="print-page-selection-error" role="alert" className="text-xs text-red-600 mt-1">
            {selectionError}
          </p>
        )}
      </div>

      {/* 奇偶页 */}
      <div>
        <label className="label">页面筛选</label>
        <div className="flex gap-2">
          {PAGE_FILTER_OPTIONS.map((f) => (
            <button
              key={f.value}
              className={`btn flex-1 text-sm ${options.pageFilter === f.value ? 'bg-accent text-white' : 'bg-paper-100 text-ink-600'}`}
              onClick={() => update('pageFilter', f.value as PrintOptionsType['pageFilter'])}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {/* 双面打印 */}
      <div>
        <label className="label">单/双面</label>
        <select
          className="select"
          value={options.duplex}
          onChange={(e) => update('duplex', e.target.value as PrintOptionsType['duplex'])}
        >
          {DUPLEX_OPTIONS.map((d) => (
            <option key={d.value} value={d.value}>{d.label}</option>
          ))}
        </select>
        {options.duplex !== 'off' && (
          <p className="text-xs text-amber-600 mt-1">
            * 本打印机需手动翻转纸张实现双面打印
          </p>
        )}
      </div>
      </div>

      {countingPages && (
        <p className="text-xs text-ink-400" role="status">正在读取 PDF 页数，完成后即可校验页码并打印。</p>
      )}
      {!countingPages && hasUnknownPageCount && !selectionError && (
        <p className="text-xs text-amber-600">
          部分文件页数暂未知（例如 Office 文件），暂不估算总用纸；服务端转换后会按每个文件的真实页数校验，范围无效不会改为打印全部。
        </p>
      )}

      {/* 用纸预估 */}
      {sheets !== null && sheets > 0 && (
        <div className="flex items-center gap-2 px-3 py-2 bg-blue-50 dark:bg-blue-950/30 rounded-lg text-sm text-blue-700 dark:text-blue-300">
          <FileText className="w-4 h-4 shrink-0" />
          <span>
            预计用纸 <strong>{sheets}</strong> 张
            {options.copies > 1 && <span className="text-blue-500">（{options.copies} 份 × {Math.ceil(sheets / options.copies)} 张）</span>}
          </span>
        </div>
      )}
    </div>
  )
}

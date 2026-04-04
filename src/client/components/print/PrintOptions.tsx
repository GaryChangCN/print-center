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

export function PrintOptions({
  options,
  onChange,
  totalPages,
}: {
  options: PrintOptionsType
  onChange: (opts: PrintOptionsType) => void
  totalPages?: number
}) {
  const update = <K extends keyof PrintOptionsType>(key: K, value: PrintOptionsType[K]) => {
    onChange({ ...options, [key]: value })
  }

  // 用纸预估
  const estimateSheets = () => {
    if (!totalPages || totalPages === 0) return null

    // 页码筛选后的页数
    let pages = totalPages
    if (options.pageRange) {
      pages = parsePageRange(options.pageRange, totalPages)
    }
    if (options.pageFilter === 'odd') {
      pages = Math.ceil(pages / 2)
    } else if (options.pageFilter === 'even') {
      pages = Math.floor(pages / 2)
    }

    // N-up 合并
    const sheetsPerCopy = Math.ceil(pages / options.nup)

    // 双面
    const physicalSheets = options.duplex !== 'off'
      ? Math.ceil(sheetsPerCopy / 2)
      : sheetsPerCopy

    return physicalSheets * options.copies
  }

  const sheets = estimateSheets()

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
        <label className="label">页码范围</label>
        <input
          className="input"
          placeholder="全部页（或输入如 1-3,5）"
          value={options.pageRange}
          onChange={(e) => update('pageRange', e.target.value)}
        />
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

/** 解析页码范围字符串，返回实际页数 */
function parsePageRange(range: string, total: number): number {
  const pages = new Set<number>()
  const parts = range.split(',').map((s) => s.trim()).filter(Boolean)

  for (const part of parts) {
    const match = part.match(/^(\d+)\s*-\s*(\d+)$/)
    if (match) {
      const start = Math.max(1, parseInt(match[1], 10))
      const end = Math.min(total, parseInt(match[2], 10))
      for (let i = start; i <= end; i++) pages.add(i)
    } else {
      const n = parseInt(part, 10)
      if (n >= 1 && n <= total) pages.add(n)
    }
  }

  return pages.size || total
}

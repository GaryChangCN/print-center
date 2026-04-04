import { useEffect, useRef, useState, useCallback } from 'react'
import { ChevronLeft, ChevronRight, ZoomIn, ZoomOut, Maximize } from 'lucide-react'
import * as pdfjsLib from 'pdfjs-dist'
import type { PrintOptions } from '../../lib/types'
import { PAPER_DIMENSIONS } from '../../lib/constants'

pdfjsLib.GlobalWorkerOptions.workerSrc = `https://cdnjs.cloudflare.com/ajax/libs/pdf.js/${pdfjsLib.version}/pdf.worker.min.mjs`

interface Props {
  file: File
  options?: PrintOptions
}

/** 将 PDF 页面渲染到离屏 canvas，返回该 canvas */
async function renderPageToOffscreen(
  page: pdfjsLib.PDFPageProxy,
  scale: number,
): Promise<HTMLCanvasElement> {
  const viewport = page.getViewport({ scale })
  const canvas = document.createElement('canvas')
  const dpr = window.devicePixelRatio || 1
  canvas.width = viewport.width * dpr
  canvas.height = viewport.height * dpr
  const ctx = canvas.getContext('2d')!
  ctx.scale(dpr, dpr)
  await page.render({ canvasContext: ctx, viewport }).promise
  return canvas
}

export function PdfPreview({ file, options }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const [pdf, setPdf] = useState<pdfjsLib.PDFDocumentProxy | null>(null)
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [scale, setScale] = useState(1)
  const [loading, setLoading] = useState(true)
  const [pageInput, setPageInput] = useState('1')

  // 加载 PDF
  useEffect(() => {
    let cancelled = false
    const url = URL.createObjectURL(file)

    pdfjsLib.getDocument(url).promise.then((doc) => {
      if (cancelled) return
      setPdf((prev) => {
        prev?.destroy()
        return doc
      })
      setTotal(doc.numPages)
      setPage(1)
      setPageInput('1')
      setLoading(false)
    }).catch(() => {
      setLoading(false)
    })

    return () => {
      cancelled = true
      URL.revokeObjectURL(url)
    }
  }, [file])

  // 清理 PDF 文档
  useEffect(() => {
    return () => {
      pdf?.destroy()
    }
  }, [pdf])

  // 渲染页面到 canvas
  useEffect(() => {
    if (!pdf || !canvasRef.current || !containerRef.current) return
    let cancelled = false

    const doRender = async () => {
      const canvas = canvasRef.current!
      const ctx = canvas.getContext('2d')!
      const dpr = window.devicePixelRatio || 1

      // 纸张尺寸（mm），根据方向调整
      const orientation = options?.orientation || 'portrait'
      const paperKey = options?.paperSize || 'A4'
      const paperMm = PAPER_DIMENSIONS[paperKey] || PAPER_DIMENSIONS.A4
      const paperW = orientation === 'landscape' ? paperMm.height : paperMm.width
      const paperH = orientation === 'landscape' ? paperMm.width : paperMm.height
      const paperAspect = paperW / paperH

      // 容器内纸张的显示尺寸
      const container = containerRef.current!
      const maxW = container.clientWidth - 32
      const maxH = Math.min(window.innerHeight * 0.6, 600)
      let displayW: number, displayH: number

      if (maxW / maxH > paperAspect) {
        displayH = maxH * scale
        displayW = displayH * paperAspect
      } else {
        displayW = maxW * scale
        displayH = displayW / paperAspect
      }

      // 设置 canvas 尺寸
      canvas.width = displayW * dpr
      canvas.height = displayH * dpr
      canvas.style.width = `${displayW}px`
      canvas.style.height = `${displayH}px`

      ctx.scale(dpr, dpr)

      // 白色纸张背景
      ctx.fillStyle = '#ffffff'
      ctx.fillRect(0, 0, displayW, displayH)

      const grayscale = options?.colorMode === 'grayscale'
      const nup = options?.nup || 1

      if (nup === 1) {
        // 单页模式
        const p = await pdf.getPage(page)
        if (cancelled) return
        const pdfViewport = p.getViewport({ scale: 1 })

        // 计算 PDF 页面在纸张上的缩放
        const scaleX = displayW / pdfViewport.width
        const scaleY = displayH / pdfViewport.height
        const contentScale = Math.min(scaleX, scaleY)

        // 先渲染到离屏 canvas
        const offscreen = await renderPageToOffscreen(p, contentScale)
        if (cancelled) return

        const renderW = pdfViewport.width * contentScale
        const renderH = pdfViewport.height * contentScale
        const offsetX = (displayW - renderW) / 2
        const offsetY = (displayH - renderH) / 2

        ctx.save()
        if (grayscale) ctx.filter = 'grayscale(100%)'
        ctx.drawImage(offscreen, 0, 0, offscreen.width, offscreen.height, offsetX, offsetY, renderW, renderH)
        ctx.restore()
      } else {
        // N-up 模式
        const cols = nup === 2 ? 2 : 2
        const rows = nup === 2 ? 1 : 2
        const cellW = displayW / cols
        const cellH = displayH / rows
        const startPage = Math.floor((page - 1) / nup) * nup + 1

        for (let i = 0; i < nup; i++) {
          const pn = startPage + i
          if (pn > total) break

          const pg = await pdf.getPage(pn)
          if (cancelled) return
          const pgViewport = pg.getViewport({ scale: 1 })
          const sx = cellW / pgViewport.width
          const sy = cellH / pgViewport.height
          const cs = Math.min(sx, sy)

          const offscreen = await renderPageToOffscreen(pg, cs)
          if (cancelled) return

          const rw = pgViewport.width * cs
          const rh = pgViewport.height * cs
          const col = i % cols
          const row = Math.floor(i / cols)
          const ox = col * cellW + (cellW - rw) / 2
          const oy = row * cellH + (cellH - rh) / 2

          ctx.save()
          if (grayscale) ctx.filter = 'grayscale(100%)'
          ctx.drawImage(offscreen, 0, 0, offscreen.width, offscreen.height, ox, oy, rw, rh)
          ctx.restore()
        }

        // 画格子分割线
        ctx.strokeStyle = '#e5e5e5'
        ctx.lineWidth = 0.5
        if (cols === 2) {
          ctx.beginPath()
          ctx.moveTo(displayW / 2, 0)
          ctx.lineTo(displayW / 2, displayH)
          ctx.stroke()
        }
        if (rows === 2) {
          ctx.beginPath()
          ctx.moveTo(0, displayH / 2)
          ctx.lineTo(displayW, displayH / 2)
          ctx.stroke()
        }
      }
    }

    doRender()

    return () => { cancelled = true }
  }, [pdf, page, scale, total, options?.orientation, options?.paperSize, options?.nup, options?.colorMode])

  const fitToPage = useCallback(() => setScale(1), [])

  // 页码跳转
  const handlePageInput = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      const n = parseInt(pageInput, 10)
      if (n >= 1 && n <= total) {
        setPage(n)
      } else {
        setPageInput(String(page))
      }
    }
  }

  // 键盘翻页
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement) return
      if (e.key === 'ArrowLeft' && page > 1) setPage((p) => p - 1)
      if (e.key === 'ArrowRight' && page < total) setPage((p) => p + 1)
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [page, total])

  // N-up 页码显示
  const nup = options?.nup || 1
  const displayPage = nup > 1 ? Math.ceil(page / nup) : page
  const displayTotal = nup > 1 ? Math.ceil(total / nup) : total

  useEffect(() => {
    setPageInput(String(displayPage))
  }, [displayPage])

  if (loading) {
    return (
      <div className="card text-center py-8 text-ink-400 text-sm">
        <div className="animate-pulse">加载预览...</div>
      </div>
    )
  }

  if (!pdf) return null

  return (
    <div className="card space-y-3">
      {/* 工具栏 */}
      <div className="flex items-center justify-between text-sm">
        <div className="flex items-center gap-1">
          <button
            className="p-1 rounded hover:bg-paper-200 disabled:opacity-30"
            onClick={() => setPage((p) => Math.max(1, nup > 1 ? p - nup : p - 1))}
            disabled={page <= 1}
          >
            <ChevronLeft className="w-4 h-4" />
          </button>
          <div className="flex items-center gap-1 text-ink-600">
            <input
              type="text"
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value)}
              onKeyDown={handlePageInput}
              onBlur={() => setPageInput(String(displayPage))}
              className="w-8 text-center bg-paper-100 rounded px-1 py-0.5 text-xs border border-paper-300 focus:border-accent focus:outline-none"
            />
            <span className="text-ink-400">/ {displayTotal}</span>
          </div>
          <button
            className="p-1 rounded hover:bg-paper-200 disabled:opacity-30"
            onClick={() => setPage((p) => Math.min(total, nup > 1 ? p + nup : p + 1))}
            disabled={nup > 1 ? page + nup > total : page >= total}
          >
            <ChevronRight className="w-4 h-4" />
          </button>
        </div>
        <div className="flex items-center gap-1">
          <button
            className="p-1 rounded hover:bg-paper-200 disabled:opacity-30"
            onClick={() => setScale((s) => Math.max(0.5, +(s - 0.25).toFixed(2)))}
            disabled={scale <= 0.5}
          >
            <ZoomOut className="w-4 h-4" />
          </button>
          <span className="text-ink-500 min-w-[3rem] text-center text-xs">
            {Math.round(scale * 100)}%
          </span>
          <button
            className="p-1 rounded hover:bg-paper-200 disabled:opacity-30"
            onClick={() => setScale((s) => Math.min(3, +(s + 0.25).toFixed(2)))}
            disabled={scale >= 3}
          >
            <ZoomIn className="w-4 h-4" />
          </button>
          <button
            className="p-1 rounded hover:bg-paper-200 text-ink-500"
            onClick={fitToPage}
            title="适应页面"
          >
            <Maximize className="w-4 h-4" />
          </button>
        </div>
      </div>
      {/* 预览区域 - 模拟纸张 */}
      <div
        ref={containerRef}
        className="overflow-auto max-h-[65vh] bg-paper-100 rounded-lg flex justify-center items-start p-4"
      >
        <canvas
          ref={canvasRef}
          className="shadow-lg rounded-sm"
          style={{ display: 'block' }}
        />
      </div>
    </div>
  )
}

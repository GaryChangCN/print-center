import { useEffect, useRef, useState, useCallback } from 'react'
import { ZoomIn, ZoomOut, Maximize } from 'lucide-react'
import type { PrintOptions } from '../../lib/types'
import { PAPER_DIMENSIONS } from '../../lib/constants'

interface Props {
  file: File
  options?: PrintOptions
}

export function ImagePreview({ file, options }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const [scale, setScale] = useState(1)
  const [imgEl, setImgEl] = useState<HTMLImageElement | null>(null)

  // 加载图片
  useEffect(() => {
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => setImgEl(img)
    img.src = url
    return () => {
      URL.revokeObjectURL(url)
    }
  }, [file])

  // 渲染到 canvas
  useEffect(() => {
    if (!imgEl || !canvasRef.current || !containerRef.current) return

    const canvas = canvasRef.current
    const ctx = canvas.getContext('2d')!
    const dpr = window.devicePixelRatio || 1

    // 纸张尺寸
    const orientation = options?.orientation || 'portrait'
    const paperKey = options?.paperSize || 'A4'
    const paperMm = PAPER_DIMENSIONS[paperKey] || PAPER_DIMENSIONS.A4
    const paperW = orientation === 'landscape' ? paperMm.height : paperMm.width
    const paperH = orientation === 'landscape' ? paperMm.width : paperMm.height
    const paperAspect = paperW / paperH

    // 容器尺寸
    const container = containerRef.current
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

    // 图片在纸张中的缩放
    const imgW = imgEl.naturalWidth
    const imgH = imgEl.naturalHeight
    const scaleX = displayW / imgW
    const scaleY = displayH / imgH
    const imgScale = Math.min(scaleX, scaleY)
    const renderW = imgW * imgScale
    const renderH = imgH * imgScale

    // 设置 canvas
    canvas.width = displayW * dpr
    canvas.height = displayH * dpr
    canvas.style.width = `${displayW}px`
    canvas.style.height = `${displayH}px`

    ctx.scale(dpr, dpr)
    // 白色纸张背景
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, displayW, displayH)

    // 灰度
    if (options?.colorMode === 'grayscale') {
      ctx.filter = 'grayscale(100%)'
    }

    // 居中绘制图片
    const offsetX = (displayW - renderW) / 2
    const offsetY = (displayH - renderH) / 2
    ctx.drawImage(imgEl, offsetX, offsetY, renderW, renderH)
    ctx.filter = 'none'
  }, [imgEl, scale, options?.orientation, options?.paperSize, options?.colorMode])

  const fitToPage = useCallback(() => setScale(1), [])

  if (!imgEl) {
    return (
      <div className="card text-center py-8 text-ink-400 text-sm">
        <div className="animate-pulse">加载预览...</div>
      </div>
    )
  }

  return (
    <div className="card space-y-3">
      {/* 工具栏 */}
      <div className="flex items-center justify-end text-sm">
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
      {/* 预览区域 */}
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

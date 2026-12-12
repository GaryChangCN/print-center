import { useState, useEffect } from 'react'
import { Printer, Send, ChevronLeft, ChevronRight } from 'lucide-react'
import toast from 'react-hot-toast'
import * as pdfjsLib from 'pdfjs-dist'
import { FileDropzone } from './FileDropzone'
import { PrintOptions } from './PrintOptions'
import { PrinterStatus } from './PrinterStatus'
import { StatusBadge } from '../shared/StatusBadge'
import type { PrintOptions as PrintOptionsType } from '../../lib/types'
import { uploadFile, submitPrint, getPrintStatus } from '../../lib/api'
import { PdfPreview } from '../shared/PdfPreview'
import { ImagePreview } from '../shared/ImagePreview'
import { selectPageIndices, validatePageSelection } from '../../../shared/page-selection'

interface FileJobStatus {
  fileName: string
  stage: 'pending' | 'uploading' | 'submitting' | 'printing' | 'completed' | 'failed'
  uploadProgress: number
  printStatus: string | null
}

export function PrintTab() {
  const [files, setFiles] = useState<File[]>([])
  const [previewIndex, setPreviewIndex] = useState(0)
  const [pageCounts, setPageCounts] = useState<{
    files: File[]
    counts: Array<number | null>
    counting: boolean
  }>({ files: [], counts: [], counting: false })
  const [options, setOptions] = useState<PrintOptionsType>({
    copies: 1,
    paperSize: 'A4',
    orientation: 'portrait',
    pageRange: '',
    duplex: 'off',
    nup: 1,
    colorMode: 'color',
    pageFilter: 'all',
    scaling: 'fit',
  })
  const [loading, setLoading] = useState(false)
  const [fileStatuses, setFileStatuses] = useState<FileJobStatus[]>([])

  // 页码范围针对每个文件的原始页码；Office/读取失败不能按1页误拦。
  useEffect(() => {
    let cancelled = false
    const counts: Array<number | null> = files.map(file => file.type.startsWith('image/') ? 1 : null)
    const tasks = new Set<pdfjsLib.PDFDocumentLoadingTask>()
    const urls = new Set<string>()
    const hasPdf = files.some(file => file.type === 'application/pdf')
    setPageCounts({ files, counts: [...counts], counting: hasPdf })

    const countPages = async () => {
      for (let index = 0; index < files.length; index++) {
        if (cancelled) break
        const file = files[index]
        if (file.type !== 'application/pdf') continue
        let url: string | undefined
        let task: pdfjsLib.PDFDocumentLoadingTask | undefined
        try {
          url = URL.createObjectURL(file)
          urls.add(url)
          task = pdfjsLib.getDocument(url)
          tasks.add(task)
          const doc = await task.promise
          if (!cancelled) counts[index] = doc.numPages
        } catch {
          counts[index] = null
        } finally {
          if (task && tasks.delete(task)) await task.destroy().catch(() => undefined)
          if (url && urls.delete(url)) URL.revokeObjectURL(url)
        }
      }
      if (!cancelled) setPageCounts({ files, counts, counting: false })
    }

    void countPages()
    return () => {
      cancelled = true
      for (const task of tasks) {
        tasks.delete(task)
        void task.destroy().catch(() => undefined)
      }
      for (const url of urls) URL.revokeObjectURL(url)
      urls.clear()
    }
  }, [files])

  // Bind metadata to this exact file list so reorder/removal never reuses a
  // previous document's count while its new asynchronous count is pending.
  const countingPages = files.some(file => file.type === 'application/pdf') &&
    (pageCounts.files !== files || pageCounts.counting)
  let selectionError: string | null = null
  let selectedPageCounts: Array<number | null> = []
  try {
    validatePageSelection(options.pageRange, options.pageFilter)
    selectedPageCounts = files.map((file, index) => {
      const total = pageCounts.files === files
        ? pageCounts.counts[index] ?? null
        : file.type.startsWith('image/') ? 1 : null
      if (total === null) return null
      try {
        return selectPageIndices(options.pageRange, options.pageFilter, total).length
      } catch (error) {
        throw new Error(`${file.name}（共 ${total} 页）：${error instanceof Error ? error.message : '页码选择无效'}`)
      }
    })
  } catch (error) {
    selectionError = `页码设置有误：${error instanceof Error ? error.message : '请检查页码范围与奇偶筛选'}`
  }

  // 切换文件时修正索引
  useEffect(() => {
    if (previewIndex >= files.length) {
      setPreviewIndex(Math.max(0, files.length - 1))
    }
  }, [files.length, previewIndex])

  const overallStage = () => {
    if (fileStatuses.length === 0) return ''
    if (fileStatuses.some((s) => s.stage === 'uploading')) return 'uploading'
    if (fileStatuses.some((s) => s.stage === 'submitting')) return 'submitting'
    if (fileStatuses.some((s) => s.stage === 'printing')) return 'printing'
    if (fileStatuses.every((s) => s.stage === 'completed' || s.stage === 'failed')) return 'done'
    return 'printing'
  }

  const sendNotification = (title: string, body: string) => {
    if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      new Notification(title, { body, icon: '/icon.svg' })
    }
  }

  const requestNotificationPermission = async () => {
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
      await Notification.requestPermission()
    }
  }

  const handlePrint = async () => {
    if (files.length === 0) {
      toast.error('请先选择文件')
      return
    }
    if (selectionError) {
      toast.error(selectionError)
      return
    }
    if (countingPages) {
      toast.error('正在读取 PDF 页数，请稍后打印')
      return
    }

    await requestNotificationPermission()

    setLoading(true)
    const statuses: FileJobStatus[] = files.map((f) => ({
      fileName: f.name,
      stage: 'pending',
      uploadProgress: 0,
      printStatus: null,
    }))
    setFileStatuses([...statuses])

    const printOptions = {
      copies: options.copies,
      paperSize: options.paperSize,
      orientation: options.orientation,
      pageRange: options.pageRange || undefined,
      duplex: options.duplex,
      nup: options.nup,
      colorMode: options.colorMode,
      pageFilter: options.pageFilter,
    }

    let completedCount = 0
    let failedCount = 0
    const totalFiles = files.length

    for (let i = 0; i < files.length; i++) {
      const file = files[i]

      try {
        statuses[i] = { ...statuses[i], stage: 'uploading' }
        setFileStatuses([...statuses])

        const uploaded = await uploadFile(file, (p) => {
          statuses[i] = { ...statuses[i], uploadProgress: p }
          setFileStatuses([...statuses])
        })

        statuses[i] = { ...statuses[i], stage: 'submitting', uploadProgress: 100 }
        setFileStatuses([...statuses])

        const { jobId } = await submitPrint(uploaded.id, printOptions)

        statuses[i] = { ...statuses[i], stage: 'printing', printStatus: 'queued' }
        setFileStatuses([...statuses])

        await new Promise<void>((resolve) => {
          const poll = setInterval(async () => {
            try {
              const { status } = await getPrintStatus(jobId)
              statuses[i] = { ...statuses[i], printStatus: status }
              setFileStatuses([...statuses])

              if (status === 'completed') {
                clearInterval(poll)
                statuses[i] = { ...statuses[i], stage: 'completed' }
                setFileStatuses([...statuses])
                completedCount++
                resolve()
              } else if (status === 'failed') {
                clearInterval(poll)
                statuses[i] = { ...statuses[i], stage: 'failed' }
                setFileStatuses([...statuses])
                failedCount++
                resolve()
              }
            } catch {
              clearInterval(poll)
              statuses[i] = { ...statuses[i], stage: 'failed' }
              setFileStatuses([...statuses])
              failedCount++
              resolve()
            }
          }, 1000)
        })
      } catch (err) {
        statuses[i] = { ...statuses[i], stage: 'failed' }
        setFileStatuses([...statuses])
        failedCount++
        toast.error(`${file.name}: ${err instanceof Error ? err.message : '打印失败'}`)
      }
    }

    setLoading(false)
    if (failedCount === 0) {
      toast.success(`全部 ${totalFiles} 个文件打印完成`)
      sendNotification('打印完成', `全部 ${totalFiles} 个文件已完成打印`)
    } else if (completedCount > 0) {
      toast.success(`${completedCount} 个完成，${failedCount} 个失败`)
      sendNotification('打印完成', `${completedCount} 个完成，${failedCount} 个失败`)
    } else {
      toast.error('全部打印失败')
      sendNotification('打印失败', `${totalFiles} 个文件全部打印失败`)
    }
  }

  const overallProgress = () => {
    if (fileStatuses.length === 0) return null
    const total = fileStatuses.length
    const done = fileStatuses.filter((s) => s.stage === 'completed' || s.stage === 'failed').length
    const uploadingIdx = fileStatuses.findIndex((s) => s.stage === 'uploading')
    const partialProgress = uploadingIdx >= 0 ? fileStatuses[uploadingIdx].uploadProgress / 100 : 0
    return Math.round(((done + partialProgress) / total) * 100)
  }

  const currentStage = overallStage()
  const progress = overallProgress()

  const previewFile = files.length > 0 ? files[previewIndex] : null
  const canPreview = previewFile && (
    previewFile.type === 'application/pdf' || previewFile.type.startsWith('image/')
  )

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-ink-800 flex items-center gap-2">
        <Printer className="w-5 h-5" />
        打印
      </h2>

      <PrinterStatus />

      {files.length === 0 ? (
        <FileDropzone files={files} onFiles={setFiles} />
      ) : (
        <div className="lg:grid lg:grid-cols-2 lg:gap-6">
          {/* 左栏：文件上传 + 预览 */}
          <div className="space-y-4">
            <FileDropzone files={files} onFiles={setFiles} />

            {/* 多文件切换 */}
            {files.length > 1 && (
              <div className="flex items-center justify-center gap-3 text-sm">
                <button
                  className="p-1 rounded hover:bg-paper-200 disabled:opacity-30"
                  onClick={() => setPreviewIndex((i) => Math.max(0, i - 1))}
                  disabled={previewIndex <= 0}
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <span className="text-ink-600">
                  预览文件 {previewIndex + 1} / {files.length}
                </span>
                <button
                  className="p-1 rounded hover:bg-paper-200 disabled:opacity-30"
                  onClick={() => setPreviewIndex((i) => Math.min(files.length - 1, i + 1))}
                  disabled={previewIndex >= files.length - 1}
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </div>
            )}

            {/* 预览组件展示原文档，不把它误标为实际选页后的打印预览。 */}
            {previewFile && canPreview && (
              <p className="text-xs text-ink-400">
                原文档预览；不代表页码范围和奇偶筛选后的打印结果。实际打印按原始页码取交集。
              </p>
            )}
            {previewFile?.type === 'application/pdf' && (
              <PdfPreview file={previewFile} options={options} />
            )}
            {previewFile?.type.startsWith('image/') && (
              <ImagePreview file={previewFile} options={options} />
            )}
            {previewFile && !canPreview && (
              <div className="card text-center py-8 text-ink-400 text-sm">
                此文件类型暂不支持预览（将在服务端转换为 PDF 后打印）
              </div>
            )}
          </div>

          {/* 右栏：打印选项 + 按钮 */}
          <div className="space-y-4 mt-4 lg:mt-0">
            <PrintOptions
              options={options}
              onChange={setOptions}
              selectedPageCounts={selectedPageCounts}
              selectionError={selectionError}
              countingPages={countingPages}
            />

            <button
              className="btn-primary w-full"
              onClick={handlePrint}
              disabled={loading || Boolean(selectionError) || countingPages}
              aria-describedby={selectionError ? 'print-page-selection-error' : undefined}
            >
              <Send className="w-4 h-4" />
              {loading
                ? currentStage === 'uploading' ? '上传中...'
                : currentStage === 'submitting' ? '提交中...'
                : currentStage === 'printing' ? '打印中...'
                : '处理中...'
                : countingPages ? '正在读取页数...'
                : files.length > 1
                  ? `开始打印 (${files.length} 个文件)`
                  : '开始打印'}
            </button>

            {/* 总体进度条 */}
            {loading && progress !== null && (
              <div className="card space-y-2">
                <div className="flex items-center justify-between text-sm">
                  <span className="text-ink-600">总体进度</span>
                  <span className="text-ink-500 font-medium">{progress}%</span>
                </div>
                <div className="w-full h-2 bg-paper-200 rounded-full overflow-hidden">
                  <div
                    className="h-full bg-accent rounded-full transition-all duration-300"
                    style={{ width: `${progress}%` }}
                  />
                </div>
              </div>
            )}

            {/* 每个文件的状态 */}
            {fileStatuses.length > 0 && (
              <div className="space-y-1">
                {fileStatuses.map((fs, idx) => (
                  <div key={idx} className="card flex items-center gap-3 py-2 px-3">
                    <div className="flex-1 min-w-0">
                      <p className="text-sm text-ink-700 truncate">{fs.fileName}</p>
                    </div>
                    <div className="shrink-0">
                      {fs.stage === 'pending' && (
                        <span className="text-xs text-ink-400">等待中</span>
                      )}
                      {fs.stage === 'uploading' && (
                        <span className="text-xs text-blue-500">上传 {fs.uploadProgress}%</span>
                      )}
                      {fs.stage === 'submitting' && (
                        <span className="text-xs text-blue-500">提交中</span>
                      )}
                      {fs.stage === 'printing' && fs.printStatus && (
                        <StatusBadge status={fs.printStatus} />
                      )}
                      {fs.stage === 'completed' && (
                        <StatusBadge status="completed" />
                      )}
                      {fs.stage === 'failed' && (
                        <StatusBadge status="failed" />
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

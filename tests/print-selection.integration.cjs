// Real Web routes -> real submitPrintJob -> captured IPP, never a printer.
// Run only inside the isolated smoke container with PRINT_SELECTION_TEST_ONLY=1.
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const http = require('node:http')
const { PDFDocument } = require('pdf-lib')

function parseIpp(buffer) {
  assert.equal(buffer.readUInt16BE(2), 2, 'Mock only accepts Print-Job')
  const attrs = {}; let offset = 8; let last = ''
  while (offset < buffer.length) {
    const tag = buffer[offset++]
    if (tag === 3) return { attrs, document: buffer.subarray(offset) }
    if (tag < 16) { last = ''; continue }
    const n = buffer.readUInt16BE(offset); offset += 2
    const name = n ? buffer.toString('utf8', offset, offset + n) : last; offset += n
    const len = buffer.readUInt16BE(offset); offset += 2
    const value = buffer.subarray(offset, offset + len); offset += len
    ;(attrs[name] ||= []).push(value)
    last = name
  }
  throw new Error('IPP request has no end-of-attributes')
}
function attribute(tag, name, value) {
  const n = Buffer.from(name); const v = Buffer.isBuffer(value) ? value : Buffer.from(value)
  const header = Buffer.alloc(5 + n.length)
  header[0] = tag; header.writeUInt16BE(n.length, 1); n.copy(header, 3); header.writeUInt16BE(v.length, 3 + n.length)
  return Buffer.concat([header, v])
}

test('Web submission, upload and history send only selected original PDF pages', { timeout: 30000 }, async t => {
  assert.equal(process.env.PRINT_SELECTION_TEST_ONLY, '1', 'This integration test must run in the isolated CI container')
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pc-page-selection-'))
  const captured = []
  let getDb
  const server = http.createServer((req, res) => {
    const chunks = []
    req.on('data', data => chunks.push(data))
    req.on('end', async () => {
      try {
        const parsed = parseIpp(Buffer.concat(chunks))
        const pdf = await PDFDocument.load(parsed.document)
        captured.push({ widths: pdf.getPages().map(page => page.getWidth()), attrs: parsed.attrs })
        const header = Buffer.from([2,0,0,0,0,0,0,1,1])
        const id = Buffer.alloc(4); id.writeInt32BE(captured.length)
        res.writeHead(200, { 'Content-Type': 'application/ipp' })
        res.end(Buffer.concat([header, attribute(0x47, 'attributes-charset', 'utf-8'),
          attribute(0x48, 'attributes-natural-language', 'en'), Buffer.from([2]),
          attribute(0x21, 'job-id', id), Buffer.from([3])]))
      } catch {
        res.writeHead(500); res.end('Invalid test IPP document')
      }
    })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  t.after(async () => {
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
    if (getDb) getDb().close()
    assert.equal(path.dirname(dir), path.resolve(os.tmpdir()))
    assert.ok(path.basename(dir).startsWith('pc-page-selection-'))
    fs.rmSync(dir, { recursive: true, force: true })
  })
  process.env.DATA_DIR = dir
  process.env.MOCK_MODE = 'false'
  process.env.CUPS_SERVER = 'http://127.0.0.1:' + server.address().port
  process.env.PRINTER_NAME = 'Selection_Test'
  const { Hono } = require('hono')
  const app = new Hono()
  app.route('/print', require('../dist/server/routes/print').default)
  app.route('/history', require('../dist/server/routes/history').default)
  ;({ getDb } = require('../dist/server/db'))
  const { saveUploadedFile, getFilePath } = require('../dist/server/services/file-store')
  const pdf = await PDFDocument.create()
  for (let i = 1; i <= 6; i++) pdf.addPage([100 + i, 200]).drawText('Source ' + i)
  const original = Buffer.from(await pdf.save())
  const stored = saveUploadedFile(original, 'generated-pages.pdf', 'application/pdf')
  async function finish(response, wanted) {
    assert.equal(response.status, 200, await response.clone().text())
    const { jobId } = await response.json()
    let row
    for (let i = 0; i < 100; i++) {
      row = getDb().prepare('SELECT * FROM print_jobs WHERE id=?').get(jobId)
      if (row.status === 'completed' || row.status === 'failed') break
      await new Promise(resolve => setTimeout(resolve, 20))
    }
    assert.equal(row.status, 'completed', row.error_message)
    const request = captured[captured.length - 1]
    assert.deepEqual(request.widths, wanted)
    assert.equal(request.attrs['page-ranges'], undefined, 'Do not filter the shortened PDF a second time')
    assert.equal(request.attrs['page-set'], undefined)
    return row
  }
  function submit(options) {
    return app.request('/print/submit', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ fileId: stored.id, ...options }) })
  }
  for (const [options, wanted] of [
    [{ pageRange: '5' }, [105]],
    [{ pageRange: '2-4' }, [102,103,104]],
    [{ pageRange: '6,1-3,2' }, [101,102,103,106]],
    [{ pageRange: '2-6', pageFilter: 'odd' }, [103,105]],
    [{ pageFilter: 'even' }, [102,104,106]],
    [{ pageRange: '', pageFilter: 'all' }, [101,102,103,104,105,106]],
  ]) await t.test('submit selects ' + JSON.stringify(options), async () => finish(await submit(options), wanted))

  await t.test('history reprint preserves original-page odd/even intersection', async () => {
    const row = await finish(await submit({ pageRange: '2-6', pageFilter: 'odd' }), [103,105])
    assert.equal(row.page_range, '3,5')
    await finish(await app.request('/history/reprint/' + row.id, { method: 'POST' }), [103,105])
  })
  for (const options of [{ pageRange: '1,,3' }, { pageRange: '7' },
    { pageRange: '1,3', pageFilter: 'even' }, { pageFilter: 'bad' }, { pageRange: {} }]) {
    await t.test('bad submit sends no job: ' + JSON.stringify(options), async () => {
      const requests = captured.length
      const jobs = getDb().prepare('SELECT count(*) AS n FROM print_jobs').get().n
      const response = await submit(options)
      assert.equal(response.status, 400, await response.text())
      assert.equal(getDb().prepare('SELECT count(*) AS n FROM print_jobs').get().n, jobs)
      assert.equal(captured.length, requests)
    })
  }
  await t.test('multipart upload endpoint physically extracts requested pages too', async () => {
    const form = new FormData()
    form.set('file', new File([original], 'generated-upload.pdf', { type: 'application/pdf' }))
    form.set('pageRange', '2,6')
    await finish(await app.request('/print/upload', { method: 'POST', body: form }), [102,106])
  })
  await t.test('bad upload selection returns 400 without a print job', async () => {
    const form = new FormData()
    form.set('file', new File([original], 'generated-bad-upload.pdf', { type: 'application/pdf' }))
    form.set('pageRange', '20')
    const requests = captured.length
    const jobs = getDb().prepare('SELECT count(*) AS n FROM print_jobs').get().n
    const response = await app.request('/print/upload', { method: 'POST', body: form })
    assert.equal(response.status, 400, await response.text())
    assert.equal(captured.length, requests)
    assert.equal(getDb().prepare('SELECT count(*) AS n FROM print_jobs').get().n, jobs)
  })
  assert.deepEqual(fs.readFileSync(getFilePath(stored.id)), original, 'The stored upload must remain intact')
})

const test = require('node:test')
const assert = require('node:assert/strict')
const { PDFDocument } = require('pdf-lib')
const { parsePageRange, selectPageIndices, formatSelectedPages, PageSelectionError } = require('../dist/shared/page-selection')
const { preparePrintDocument } = require('../dist/server/services/print-document')

async function samplePdf() {
  const doc = await PDFDocument.create()
  for (let i = 1; i <= 6; i++) doc.addPage([100 + i, 200]).drawText('Source page ' + i)
  return Buffer.from(await doc.save())
}
async function widths(data) {
  return (await PDFDocument.load(data)).getPages().map(p => p.getWidth())
}

test('range parsing normalizes overlaps, ordering, spacing and Chinese commas', () => {
  assert.equal(parsePageRange('  '), null)
  assert.equal(parsePageRange(undefined), null)
  assert.deepEqual(parsePageRange('5, 1 - 3，2,6'), [{ start: 1, end: 3 }, { start: 5, end: 6 }])
  assert.deepEqual(selectPageIndices('5,1-3,2', 'all', 6), [0,1,2,4])
  assert.equal(formatSelectedPages([0,1,2,4]), '1-3,5')
})
for (const invalid of ['0', '-1', '4-2', '1,,3', '1,', 'a', '2abc', '1.5', '2-', '1e2', '2147483648', [], {}, true]) {
  test('invalid range fails closed: ' + JSON.stringify(invalid), () => {
    assert.throws(() => parsePageRange(invalid), PageSelectionError)
  })
}
test('range plus odd/even filters uses original page numbers, never count divided by two', () => {
  assert.deepEqual(selectPageIndices('2-5', 'odd', 6), [2,4])
  assert.deepEqual(selectPageIndices('2,4', 'even', 6), [1,3])
  assert.deepEqual(selectPageIndices(undefined, 'even', 6), [1,3,5])
  assert.throws(() => selectPageIndices('1,3', 'even', 6), PageSelectionError)
  assert.throws(() => selectPageIndices('7', 'all', 6), PageSelectionError)
  assert.throws(() => selectPageIndices('1', 'bogus', 6), PageSelectionError)
  assert.throws(() => selectPageIndices('1', 'all', 0), PageSelectionError)
  assert.throws(() => parsePageRange('1,'.repeat(200)), PageSelectionError)
})

test('PDF selected single page contains only that original page, not the whole upload', async () => {
  const source = await samplePdf()
  const output = await preparePrintDocument(source, 'application/pdf', '5', 'all')
  assert.deepEqual(await widths(output.data), [105])
  assert.equal(output.selectedPageCount, 1)
  assert.equal(output.resolvedPageRange, '5')
  assert.deepEqual(await widths(source), [101,102,103,104,105,106], 'original upload is untouched')
})
test('PDF noncontiguous/range/duplicates produce expected pages in source order', async () => {
  const output = await preparePrintDocument(await samplePdf(), 'application/pdf', '5,1-3,2', 'all')
  assert.deepEqual(await widths(output.data), [101,102,103,105])
  assert.equal(output.resolvedPageRange, '1-3,5')
})
test('PDF odd/even intersection is physically extracted and history records actual pages', async () => {
  const output = await preparePrintDocument(await samplePdf(), 'application/pdf', '2-6', 'odd')
  assert.deepEqual(await widths(output.data), [103,105])
  assert.equal(output.resolvedPageRange, '3,5')
})
test('all-pages request remains byte-for-byte unchanged', async () => {
  const source = await samplePdf()
  const output = await preparePrintDocument(source, 'application/pdf', '', 'all')
  assert.equal(output.data, source)
  assert.equal(output.resolvedPageRange, null)
})
test('empty/out-of-bounds/corrupt/unsupported input never falls back to printing everything', async () => {
  const source = await samplePdf()
  await assert.rejects(preparePrintDocument(source, 'application/pdf', '7', 'all'), PageSelectionError)
  await assert.rejects(preparePrintDocument(source, 'application/pdf', '1', 'even'), PageSelectionError)
  await assert.rejects(preparePrintDocument(Buffer.from('bad pdf'), 'application/pdf', '1', 'all'), PageSelectionError)
  await assert.rejects(preparePrintDocument(Buffer.from('other'), 'image/tiff', '1', 'all'), PageSelectionError)
})
test('single-page image allows only its first page and no empty even-page selection', async () => {
  const data = Buffer.from('image fixture: not decoded because no pixel processing is required')
  const output = await preparePrintDocument(data, 'image/png', '1', 'odd')
  assert.equal(output.data, data)
  assert.equal(output.resolvedPageRange, '1')
  await assert.rejects(preparePrintDocument(data, 'image/png', '2', 'all'), PageSelectionError)
  await assert.rejects(preparePrintDocument(data, 'image/jpeg', '', 'even'), PageSelectionError)
})

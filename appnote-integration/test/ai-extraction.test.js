// Hosted AI reader: client, mapping and arithmetic checks.
// Runs without a database, a model or the real service: a stub HTTP server stands in for it.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';

import { extractWithService, validateResponse, AiServiceError, serviceHealth } from '../src/extract/ai-service.js';
import { mapResponse, checkArithmetic, CALCULATED } from '../src/extract/ai-map.js';
import { readWithAiService } from '../src/extract/ai-reader.js';

const KEY = 'test-key-0123456789-abcdefghij';

// ---------------------------------------------------------------- fixtures

const f = (value, printed = value === null ? null : String(value), evidence = null) => ({ value, printed, evidence });
const ev = (snippet, page = 1) => ({ page, snippet });
const item = (o = {}) => ({
  line_no: 1,
  description: f('Pump Gasket Set', 'Pump Gasket Set', ev('2 | Pump Gasket Set | 8484 | 2 | Nos | 3,200.00 | 6,400.00')),
  specification: f(null), part_no: f(null), hsn_sac: f('8484'), quantity: f(2, '2', ev('row')),
  unit: f('Nos'), rate: f(3200, '3,200.00', ev('row')), amount: f(6400, '6,400.00', ev('row')), gst_rate: f(null),
  ...o,
});

function serviceBody(patch = {}) {
  const body = {
    request_id: 'abc', api_version: 'v1', schema_version: 'quotation-extraction.v1', verification: 'unverified',
    notice: 'unverified',
    document: { page_count: 1, pages_processed: 1, text_source: 'pdf_text', ocr_confidence: null, text_truncated: false },
    model: { provider: 'ollama', name: 'qwen2.5:3b-instruct', vision: false },
    quotation: {
      vendor: { name: f('Rainbow Marine Engineering Services', null, ev('Rainbow Marine Engineering Services')),
        gstin: f('27CLLPV6143B1ZW'), pan: f(null) },
      buyer: { name: f('Dharti Dredging & Infrastructure Limited') },
      reference: f('RMES/Q/26-27/114'), date: f('2026-07-30', '30-07-2026', ev('Date: 30-07-2026')),
      validity_days: f(30, '30 days from the date of quotation'),
      delivery: { days: f(21, 'Within 2-3 weeks from the date of PO'), text: f('Within 2-3 weeks from the date of PO'), basis: f('FOR site') },
      payment: {
        advance_percent: f(50, '50%'), credit_days: f(30, '30 days from invoice'), retention_percent: f(null),
        retention_release_days: f(null), terms_text: f('50% advance with PO, balance within 30 days from invoice'),
      },
      tax: { gst_rate: f(18, '18%'), cgst_rate: f(null), sgst_rate: f(null), igst_rate: f(null), gst_amount: f(8352, '8,352.00') },
      commercials: {
        currency: f('INR', 'Rs.'), discount_amount: f(null), freight_amount: f(1500, '1,500.00'), other_charges: f(null),
        quoted_basic: f(46400, '46,400.00', ev('Total Basic Value 46,400.00')),
        quoted_total: f(56252, '56,252.00', ev('Grand Total Rs. 56,252.00')),
      },
      warranty_text: f('12 months from date of supply'),
      line_items: [
        item({ description: f('Hoist Turbo Charger Repair Service Kit'), quantity: f(2), rate: f(20000), amount: f(40000) }),
        item(),
      ],
    },
    warnings: [],
    timing_ms: { text: 10, model: 20, total: 30 },
  };
  return { ...body, ...patch };
}

function readingOf(patchQuotation = {}, options = {}) {
  const body = serviceBody();
  body.quotation = { ...body.quotation, ...patchQuotation };
  return mapResponse(body, options);
}

// ---------------------------------------------------------------- mapping

test('maps the service response onto the fields the quotation routes read', () => {
  const r = mapResponse(serviceBody());
  assert.equal(r.ok, true);
  assert.equal(r.source, 'ai');                       // an allowed quotations.source value
  assert.match(r.method, /Hosted AI reader/);
  assert.deepEqual(
    { n: r.fields.vendor_name, g: r.fields.vendor_gstin, ref: r.fields.quotation_ref, d: r.fields.quotation_date },
    { n: 'Rainbow Marine Engineering Services', g: '27CLLPV6143B1ZW', ref: 'RMES/Q/26-27/114', d: '2026-07-30' });
  assert.equal(r.fields.validity_days, 30);
  assert.equal(r.fields.delivery_days, 21);
  assert.equal(r.fields.delivery_basis, 'FOR site');
  assert.equal(r.fields.advance_percent, 50);
  assert.equal(r.fields.credit_days, 30);
  assert.equal(r.fields.gst_rate, 18);
  assert.equal(r.fields.quoted_basic, 46400);
  assert.equal(r.fields.quoted_total, 56252);
  assert.equal(r.fields.freight_amount, 1500);
  assert.equal(r.fields.discount_amount, null, 'absent stays null, never 0');
  assert.equal(r.fields.retention_percent, null);
  assert.equal(r.items.length, 2);
  assert.equal(r.items[1].description, 'Pump Gasket Set');
  assert.equal(r.items[1].hsn_sac, '8484');
  assert.equal(r.pageCount, 1);
  assert.ok(r.confidence > 45 && r.confidence <= 85);
  assert.equal(r.needsManualEntry, false);
  assert.deepEqual(r.warnings, [], 'a clean, consistent quotation raises nothing');
});

test('keeps where each value was found, for the reviewer', () => {
  const r = mapResponse(serviceBody());
  assert.equal(r.fields._evidence.quoted_total.page, 1);
  assert.match(r.fields._evidence.quoted_total.snippet, /56,252\.00/);
  assert.equal(r.fields._evidence.quoted_total.printed, '56,252.00');
  assert.match(r.fields._item_evidence[1].description.snippet, /Pump Gasket Set/);
  JSON.stringify(r.fields);                           // it is stored as JSON in extraction_raw
});

test('every item has the properties the insert statements use', () => {
  for (const it of mapResponse(serviceBody()).items) {
    for (const key of ['line_no', 'description', 'quantity', 'unit', 'rate', 'amount', 'gst_rate',
      'specification', 'part_no', 'hsn_sac', 'needs_review']) assert.ok(key in it, key);
  }
});

test('a combined GST rate is calculated from CGST and SGST and says so', () => {
  const r = readingOf({ tax: { gst_rate: f(null), cgst_rate: f(9), sgst_rate: f(9), igst_rate: f(null), gst_amount: f(8352) } });
  assert.equal(r.fields.gst_rate, 18);
  assert.ok(r.warnings.some((w) => w.startsWith(CALCULATED) && /18%/.test(w) && /CGST 9%/.test(w)));
});

test('IGST alone is used as the rate and flagged as taken from the page', () => {
  const r = readingOf({ tax: { gst_rate: f(null), cgst_rate: f(null), sgst_rate: f(null), igst_rate: f(18), gst_amount: f(8352) } });
  assert.equal(r.fields.gst_rate, 18);
});

test('a printed rate that disagrees with its CGST and SGST halves is flagged', () => {
  const r = readingOf({ tax: { gst_rate: f(18), cgst_rate: f(6), sgst_rate: f(6), igst_rate: f(null), gst_amount: f(8352) } });
  assert.ok(r.warnings.some((w) => w.startsWith(CALCULATED) && /add up to 12%/.test(w)));
});

test('the buyer is never accepted as the supplier', () => {
  const r = readingOf({ vendor: { name: f('Dharti Dredging & Infrastructure Limited'), gstin: f(null), pan: f(null) } },
    { companyName: 'Dharti Dredging & Infrastructure Limited' });
  assert.equal(r.fields.vendor_name, null);
  assert.ok(r.warnings.some((w) => /buyer for the supplier/.test(w)));
});

test('service warnings are passed on and cost confidence; lines they touch are flagged', () => {
  const body = serviceBody({
    warnings: [
      { code: 'ungrounded_value', path: 'quotation.line_items[1].rate', message: 'Discarded a value that is not in the text.' },
      { code: 'gstin_checksum_failed', path: 'quotation.vendor.gstin', message: 'GSTIN fails the check digit.' },
    ],
  });
  const clean = mapResponse(serviceBody());
  const r = mapResponse(body);
  assert.ok(r.warnings.some((w) => w.startsWith('AI reader:') && /line_items\[1\]\.rate/.test(w)));
  assert.equal(r.items[1].needs_review, true);
  assert.equal(r.items[0].needs_review, false);
  assert.ok(r.confidence < clean.confidence);
});

test('lines missing a quantity, rate or amount are flagged and explained', () => {
  const r = readingOf({ line_items: [item({ quantity: f(null) }), item()] });
  assert.equal(r.items[0].quantity, null, 'not defaulted here');
  assert.equal(r.items[0].needs_review, true);
  assert.ok(r.warnings.some((w) => /missing a quantity, rate or amount/.test(w)));
});

test('no lines, or a very poor reading, means manual entry', () => {
  assert.equal(readingOf({ line_items: [] }).needsManualEntry, true);
  const poor = serviceBody({
    document: { page_count: 1, pages_processed: 1, text_source: 'ocr', ocr_confidence: 40, text_truncated: false },
    warnings: Array.from({ length: 6 }, () => ({ code: 'ungrounded_value', path: 'quotation.x', message: 'm' })),
  });
  const r = mapResponse(poor);
  assert.ok(r.confidence < 45);
  assert.equal(r.needsManualEntry, true);
  assert.ok(r.warnings.some((w) => /OCR confidence 40%/.test(w)));
});

test('a page-image reading is announced first because nothing could be verified', () => {
  const r = mapResponse(serviceBody({
    document: { page_count: 1, pages_processed: 1, text_source: 'vision', ocr_confidence: null, text_truncated: false },
  }));
  assert.match(r.warnings[0], /read from the page image/);
  assert.match(r.method, /page image/);
});

// -------------------------------------------------------------- arithmetic

const line = (q, r, a, n = 1) => ({ line_no: n, quantity: q, rate: r, amount: a });

test('consistent figures raise nothing', () => {
  const items = [line(2, 20000, 40000), line(2, 3200, 6400, 2)];
  const fields = { quoted_basic: 46400, discount_amount: null, freight_amount: 1500, other_charges: null, gst_rate: 18, quoted_total: 56252 };
  assert.deepEqual(checkArithmetic(fields, items, { gstAmount: 8352 }), []);
  assert.deepEqual(checkArithmetic(fields, items), []);
});

test('a line whose amount is not quantity × rate is found and located', () => {
  const found = checkArithmetic({ quoted_basic: null, quoted_total: null }, [line(2, 3200, 6400), line(3, 100, 350, 2)]);
  assert.equal(found.length, 1);
  assert.equal(found[0].itemIndex, 1);
  assert.match(found[0].text, /line 2 quantity × rate is 300\.00, but the quotation prints 350\.00/);
});

test('lines that do not add up to the printed basic are found', () => {
  const found = checkArithmetic({ quoted_basic: 50000, quoted_total: null }, [line(2, 20000, 40000), line(2, 3200, 6400, 2)]);
  assert.equal(found.length, 1);
  assert.match(found[0].text, /add up to 46,400\.00, but .* basic value of 50,000\.00/);
});

test('a partial set of amounts is not summed', () => {
  assert.deepEqual(checkArithmetic({ quoted_basic: 50000, quoted_total: null }, [line(2, 20000, 40000), line(2, 3200, null, 2)]), []);
});

test('a total that does not follow from basic, charges and GST is found', () => {
  const fields = { quoted_basic: 46400, discount_amount: null, freight_amount: 1500, other_charges: null, gst_rate: 18, quoted_total: 60000 };
  const found = checkArithmetic(fields, [], {});
  assert.equal(found.length, 1);
  assert.match(found[0].text, /come to .* but the quotation prints a total of 60,000\.00/);
});

test('freight taxed or untaxed is accepted when the total matches either way', () => {
  const base = { quoted_basic: 100000, discount_amount: 5000, freight_amount: 2000, other_charges: null, gst_rate: 18 };
  const taxedToo = (100000 - 5000 + 2000) * 1.18;      // 114,460
  const untaxed = (100000 - 5000) * 1.18 + 2000;       // 114,100
  assert.deepEqual(checkArithmetic({ ...base, quoted_total: taxedToo }, []), []);
  assert.deepEqual(checkArithmetic({ ...base, quoted_total: untaxed }, []), []);
  assert.equal(checkArithmetic({ ...base, quoted_total: 120000 }, []).length, 1);
});

test('rounding of a rupee or two is tolerated', () => {
  assert.deepEqual(checkArithmetic({ quoted_basic: 1000, quoted_total: 1181, gst_rate: 18 }, []), []);
});

test('mismatches in a mapped reading lower confidence and flag the lines', () => {
  const ok = readingOf();
  const bad = readingOf({ line_items: [item({ amount: f(9999) }), item()] });
  assert.ok(bad.warnings.some((w) => w.startsWith(CALCULATED)));
  assert.equal(bad.items[0].needs_review, true);
  assert.ok(bad.confidence < ok.confidence);
});

// ------------------------------------------------------------ the client

function stub(handler) {
  const seen = { requests: [], active: 0, maxActive: 0 };
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const raw = Buffer.concat(chunks);
    seen.requests.push({ method: req.method, url: req.url, headers: req.headers, body: raw.toString('latin1') });
    seen.active += 1;
    seen.maxActive = Math.max(seen.maxActive, seen.active);
    try {
      await handler(req, res, seen);
    } finally {
      seen.active -= 1;
    }
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => {
    const { port } = server.address();
    resolve({ url: `http://127.0.0.1:${port}`, seen, close: () => new Promise((r) => { server.closeAllConnections?.(); server.close(r); }) });
  }));
}

const json = (res, status, body, headers = {}) => {
  res.writeHead(status, { 'Content-Type': 'application/json', ...headers });
  res.end(JSON.stringify(body));
};
const env = (url, extra = {}) => ({
  EXTRACTION_SERVICE_URL: url, EXTRACTION_SERVICE_KEY: KEY, COMPANY_NAME: 'Dharti Dredging & Infrastructure Limited', ...extra,
});
const pdf = { buffer: Buffer.from('%PDF-1.4 secret-quotation-text'), originalName: 'Secret-Vendor-Offer.pdf', mimeType: 'application/pdf' };
const png = { buffer: Buffer.from([0x89, 0x50, 0x4e, 0x47]), originalName: 'scan.png', mimeType: 'image/png' };
const errorBody = (code) => ({ error: { code, message: 'x', request_id: 'r' } });

test('posts the document with the key, a neutral filename and the buyer hint', async () => {
  const s = await stub((req, res) => json(res, 200, serviceBody()));
  try {
    const body = await extractWithService(pdf, { env: env(s.url), mode: 'auto' });
    assert.equal(body.quotation.reference.value, 'RMES/Q/26-27/114');
    const r = s.seen.requests[0];
    assert.equal(r.method, 'POST');
    assert.equal(r.url, '/v1/quotations/extract');
    assert.equal(r.headers.authorization, `Bearer ${KEY}`);
    assert.match(r.headers['content-type'], /^multipart\/form-data/);
    assert.match(r.body, /filename="document\.pdf"/);
    assert.doesNotMatch(r.body, /Secret-Vendor-Offer/, 'the original filename is not sent');
    assert.match(r.body, /name="buyer_hint"[\s\S]*Dharti Dredging/);
    assert.match(r.body, /name="mode"[\s\S]*auto/);
  } finally { await s.close(); }
});

const failures = [
  [401, 'unauthorized', 'unauthorized', /API key/],
  [429, 'busy', 'busy', /busy/],
  [503, 'model_unavailable', 'service_unavailable', /not available/],
  [503, 'ocr_unavailable', 'service_unavailable', /scans/],
  [504, 'model_timeout', 'timeout', /too long/],
  [422, 'no_readable_text', 'no_text', /no readable text/],
  [422, 'invalid_document', 'bad_document', /could not open/],
  [415, 'unsupported_media_type', 'bad_document', /kind of file/],
  [413, 'file_too_large', 'bad_document', /larger/],
  [502, 'model_invalid_output', 'bad_response', /unusable/],
  [500, 'internal_error', 'service_unavailable', /HTTP 500/],
];
for (const [status, code, expected, message] of failures) {
  test(`service error ${status} ${code} becomes ${expected}`, async () => {
    const s = await stub((req, res) => json(res, status, errorBody(code)));
    try {
      await assert.rejects(extractWithService(pdf, { env: env(s.url) }), (e) => {
        assert.ok(e instanceof AiServiceError);
        assert.equal(e.code, expected);
        assert.equal(e.serviceCode, code);
        assert.match(e.message, message);
        assert.ok(!e.message.includes(KEY), 'the key never appears in an error');
        return true;
      });
    } finally { await s.close(); }
  });
}

test('an HTTP error with a non-JSON body is still a clean error', async () => {
  const s = await stub((req, res) => { res.writeHead(502); res.end('<html>Bad gateway</html>'); });
  try {
    await assert.rejects(extractWithService(pdf, { env: env(s.url) }), (e) => e.code === 'service_unavailable' && /HTTP 502/.test(e.message));
  } finally { await s.close(); }
});

test('a 200 with the wrong shape or version is rejected, not guessed at', async () => {
  for (const body of [
    { hello: 'world' },
    serviceBody({ api_version: 'v2' }),
    serviceBody({ schema_version: 'invoice-extraction.v1' }),
    { ...serviceBody(), quotation: { ...serviceBody().quotation, vendor: undefined } },
    { ...serviceBody(), quotation: { ...serviceBody().quotation, line_items: 'nope' } },
    { ...serviceBody(), warnings: undefined },
  ]) {
    const s = await stub((req, res) => json(res, 200, body));
    try {
      await assert.rejects(extractWithService(pdf, { env: env(s.url) }), (e) => e.code === 'bad_response');
    } finally { await s.close(); }
  }
  assert.throws(() => validateResponse(null), AiServiceError);
});

test('a 200 that is not JSON is a bad response', async () => {
  const s = await stub((req, res) => { res.writeHead(200); res.end('not json'); });
  try {
    await assert.rejects(extractWithService(pdf, { env: env(s.url) }), (e) => e.code === 'bad_response');
  } finally { await s.close(); }
});

test('a service that never answers times out', async () => {
  const s = await stub(async (req, res) => { await new Promise((r) => setTimeout(r, 1500)); json(res, 200, serviceBody()); });
  try {
    const started = Date.now();
    await assert.rejects(extractWithService(pdf, { env: env(s.url, { EXTRACTION_SERVICE_TIMEOUT_MS: '300' }) }),
      (e) => e.code === 'timeout' && /did not answer within/.test(e.message));
    assert.ok(Date.now() - started < 1400);
  } finally { await s.close(); }
});

test('a service that is down is unreachable', async () => {
  await assert.rejects(extractWithService(pdf, { env: env('http://127.0.0.1:9') }),
    (e) => e.code === 'unreachable' && /could not be reached/.test(e.message));
});

test('missing configuration is reported before anything is sent', async () => {
  await assert.rejects(extractWithService(pdf, { env: {} }), (e) => e.code === 'not_configured' && /EXTRACTION_SERVICE_URL/.test(e.message));
  await assert.rejects(extractWithService(pdf, { env: { EXTRACTION_SERVICE_URL: 'http://x' } }),
    (e) => e.code === 'not_configured' && /EXTRACTION_SERVICE_KEY/.test(e.message));
  await assert.rejects(extractWithService(pdf, { env: { EXTRACTION_SERVICE_URL: 'ftp://x', EXTRACTION_SERVICE_KEY: KEY } }),
    (e) => e.code === 'not_configured');
});

test('requests are queued one at a time by default', async () => {
  const s = await stub(async (req, res) => { await new Promise((r) => setTimeout(r, 120)); json(res, 200, serviceBody()); });
  try {
    await Promise.all([1, 2, 3].map(() => extractWithService(pdf, { env: env(s.url) })));
    assert.equal(s.seen.requests.length, 3);
    assert.equal(s.seen.maxActive, 1);
  } finally { await s.close(); }
});

test('health check never throws and reports what it found', async () => {
  const s = await stub((req, res) => json(res, 200, { status: 'ok', ollama: { model: 'm' } }));
  try {
    assert.deepEqual(await serviceHealth({ env: env(s.url) }), { configured: true, ok: true, status: 'ok', model: 'm' });
  } finally { await s.close(); }
  assert.equal((await serviceHealth({ env: env('http://127.0.0.1:9') })).ok, false);
  assert.equal((await serviceHealth({ env: {} })).configured, false);
});

// ------------------------------------------------------ the reader (never throws)

test('the reader returns a result for a good response and prefers a PDF', async () => {
  const s = await stub((req, res) => json(res, 200, serviceBody()));
  try {
    const outcome = await readWithAiService([png, pdf], { env: env(s.url) });
    assert.ok(outcome.result);
    assert.match(s.seen.requests[0].body, /filename="document\.pdf"/);
    assert.ok(outcome.result.warnings.some((w) => /Only one attached file was read/.test(w)));
  } finally { await s.close(); }
});

test('the reader turns every failure into a reason instead of throwing', async () => {
  const down = await readWithAiService([pdf], { env: env('http://127.0.0.1:9') });
  assert.equal(down.code, 'unreachable');
  assert.match(down.failure, /could not be reached/);

  const notConfigured = await readWithAiService([pdf], { env: {} });
  assert.equal(notConfigured.code, 'not_configured');

  const unsupported = await readWithAiService([{ buffer: Buffer.from('x'), originalName: 'offer.docx', mimeType: 'application/msword' }], { env: env('http://x') });
  assert.equal(unsupported.code, 'bad_document');

  const s = await stub((req, res) => json(res, 504, errorBody('model_timeout')));
  try {
    assert.equal((await readWithAiService([pdf], { env: env(s.url) })).code, 'timeout');
  } finally { await s.close(); }
});

test('nothing sensitive is logged while reading, succeeding or failing', async () => {
  const logged = [];
  const originals = {};
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) {
    originals[level] = console[level];
    console[level] = (...args) => logged.push(args.join(' '));
  }
  const good = await stub((req, res) => json(res, 200, serviceBody()));
  const bad = await stub((req, res) => json(res, 401, errorBody('unauthorized')));
  try {
    await readWithAiService([pdf], { env: env(good.url) });
    await readWithAiService([pdf], { env: env(bad.url) });
    await readWithAiService([pdf], { env: env('http://127.0.0.1:9') });
  } finally {
    for (const level of Object.keys(originals)) console[level] = originals[level];
    await good.close(); await bad.close();
  }
  const text = logged.join('\n');
  for (const secret of [KEY, 'Secret-Vendor-Offer', 'secret-quotation-text', '56,252', 'Rainbow Marine']) {
    assert.ok(!text.includes(secret), `${secret} must not be logged`);
  }
});

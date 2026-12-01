// Client for the separately hosted quotation extraction service (docAI).
//
// AppNote does not load or run any model. It posts a document to the service's
// versioned HTTP API and receives values that are *unverified*: every one still
// goes to the review screen. Nothing here logs document content, extracted
// values, or the API key.

const API_PATH = '/v1/quotations/extract';
const HEALTH_PATH = '/v1/health';
const SCHEMA_VERSION = 'quotation-extraction.v1';

export class AiServiceError extends Error {
  /**
   * @param {string} code  stable code: not_configured | unreachable | timeout | unauthorized | busy |
   *                       service_unavailable | no_text | bad_document | bad_response | service_error
   */
  constructor(code, message, { status = null, serviceCode = null } = {}) {
    super(message);
    this.name = 'AiServiceError';
    this.code = code;
    this.status = status;
    this.serviceCode = serviceCode;
  }
}

export function readConfig(env = process.env) {
  const url = String(env.EXTRACTION_SERVICE_URL || '').trim().replace(/\/+$/, '');
  const apiKey = String(env.EXTRACTION_SERVICE_KEY || '').trim();
  const timeoutMs = Number(env.EXTRACTION_SERVICE_TIMEOUT_MS || 330000);
  const concurrency = Math.max(1, Number(env.EXTRACTION_SERVICE_CONCURRENCY || 1));
  const fallback = String(env.EXTRACTION_SERVICE_FALLBACK || 'local').toLowerCase() === 'manual' ? 'manual' : 'local';
  return {
    url,
    apiKey,
    timeoutMs: Number.isFinite(timeoutMs) && timeoutMs > 0 ? timeoutMs : 330000,
    concurrency,
    fallback,
    buyerHint: String(env.COMPANY_NAME || '').trim().slice(0, 200),
  };
}

export function assertConfigured(config) {
  if (!config.url || !/^https?:\/\//i.test(config.url)) {
    throw new AiServiceError('not_configured',
      'EXTRACTION_SERVICE_URL is not set to an http(s) address, so the AI reader cannot be used.');
  }
  if (!config.apiKey) {
    throw new AiServiceError('not_configured', 'EXTRACTION_SERVICE_KEY is not set, so the AI reader cannot be used.');
  }
}

// One request at a time by default, matching a CPU-only service. Others wait here
// rather than being refused by the service's own limit.
const queues = new Map();
function limiter(limit) {
  if (!queues.has(limit)) queues.set(limit, { active: 0, waiting: [] });
  const state = queues.get(limit);
  return async (task) => {
    if (state.active >= limit) await new Promise((resolve) => state.waiting.push(resolve));
    state.active += 1;
    try {
      return await task();
    } finally {
      state.active -= 1;
      state.waiting.shift()?.();
    }
  };
}

const FRIENDLY = {
  unauthorized: 'The AI reader rejected AppNote’s API key. Check EXTRACTION_SERVICE_KEY.',
  busy: 'The AI reader is busy with other documents.',
  model_timeout: 'The AI reader took too long to answer.',
  request_timeout: 'The AI reader took too long to answer.',
  ocr_timeout: 'The AI reader took too long to read the scan.',
  model_unavailable: 'The AI model is not available right now.',
  ocr_unavailable: 'The AI reader cannot read scans right now.',
  model_invalid_output: 'The AI reader returned an unusable answer.',
  no_readable_text: 'The AI reader found no readable text in the document.',
  invalid_document: 'The AI reader could not open the file.',
  unsupported_media_type: 'The AI reader does not accept this kind of file.',
  file_too_large: 'The file is larger than the AI reader accepts.',
};

function classify(serviceCode, status) {
  if (serviceCode === 'unauthorized') return 'unauthorized';
  if (serviceCode === 'busy') return 'busy';
  if (/timeout/.test(serviceCode || '')) return 'timeout';
  if (serviceCode === 'model_unavailable' || serviceCode === 'ocr_unavailable') return 'service_unavailable';
  if (serviceCode === 'no_readable_text') return 'no_text';
  if (['invalid_document', 'unsupported_media_type', 'file_too_large', 'invalid_request'].includes(serviceCode)) return 'bad_document';
  if (serviceCode === 'model_invalid_output') return 'bad_response';
  return status >= 500 ? 'service_unavailable' : 'service_error';
}

const MIME_EXT = { 'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg', 'image/jpg': 'jpg',
  'image/webp': 'webp', 'image/bmp': 'bmp', 'image/tiff': 'tiff' };

/**
 * Sends one document and returns the validated service response.
 * @param {{buffer: Buffer, mimeType?: string}} file
 */
export async function extractWithService(file, { env = process.env, mode } = {}) {
  const config = readConfig(env);
  assertConfigured(config);

  return limiter(config.concurrency)(async () => {
    const ext = MIME_EXT[file.mimeType] || 'bin';
    const form = new FormData();
    // A neutral filename: the original name can contain business information.
    form.append('file', new Blob([file.buffer], { type: file.mimeType || 'application/octet-stream' }), `document.${ext}`);
    if (mode) form.append('mode', mode);
    if (config.buyerHint) form.append('buyer_hint', config.buyerHint);

    let response;
    try {
      response = await fetch(`${config.url}${API_PATH}`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${config.apiKey}`, Accept: 'application/json' },
        body: form,
        signal: AbortSignal.timeout(config.timeoutMs),
      });
    } catch (error) {
      if (error?.name === 'TimeoutError' || error?.name === 'AbortError') {
        throw new AiServiceError('timeout', `The AI reader did not answer within ${Math.round(config.timeoutMs / 1000)} seconds.`);
      }
      throw new AiServiceError('unreachable', 'The AI reader could not be reached. Check that the service is running and EXTRACTION_SERVICE_URL is correct.');
    }

    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }

    if (!response.ok) {
      const serviceCode = body?.error?.code || null;
      throw new AiServiceError(
        classify(serviceCode, response.status),
        FRIENDLY[serviceCode] || `The AI reader returned an error (HTTP ${response.status}).`,
        { status: response.status, serviceCode },
      );
    }
    return validateResponse(body);
  });
}

const isField = (v) => v && typeof v === 'object' && !Array.isArray(v) && 'value' in v && 'printed' in v && 'evidence' in v;

/** Rejects anything that is not the documented v1 shape, rather than guessing at it. */
export function validateResponse(body) {
  const bad = (why) => new AiServiceError('bad_response', `The AI reader sent a response AppNote does not understand (${why}).`);
  if (!body || typeof body !== 'object') throw bad('not JSON');
  if (body.api_version !== 'v1' || body.schema_version !== SCHEMA_VERSION) throw bad('unexpected version');
  const q = body.quotation;
  if (!q || typeof q !== 'object') throw bad('no quotation');

  const sections = {
    vendor: ['name', 'gstin', 'pan'],
    delivery: ['days', 'text', 'basis'],
    payment: ['advance_percent', 'credit_days', 'retention_percent', 'retention_release_days', 'terms_text'],
    tax: ['gst_rate', 'cgst_rate', 'sgst_rate', 'igst_rate', 'gst_amount'],
    commercials: ['currency', 'discount_amount', 'freight_amount', 'other_charges', 'quoted_basic', 'quoted_total'],
  };
  for (const [section, keys] of Object.entries(sections)) {
    if (!q[section] || typeof q[section] !== 'object') throw bad(`missing ${section}`);
    for (const key of keys) if (!isField(q[section][key])) throw bad(`bad ${section}.${key}`);
  }
  for (const key of ['reference', 'date', 'validity_days', 'warranty_text']) {
    if (!isField(q[key])) throw bad(`bad ${key}`);
  }
  if (!Array.isArray(q.line_items)) throw bad('line_items');
  for (const item of q.line_items) {
    if (!item || typeof item !== 'object' || !isField(item.description)) throw bad('bad line item');
  }
  if (!Array.isArray(body.warnings)) throw bad('warnings');
  if (!body.document || typeof body.document !== 'object') throw bad('document');
  return body;
}

/** Quick reachability check for diagnostics. Never throws. */
export async function serviceHealth({ env = process.env, timeoutMs = 5000 } = {}) {
  const config = readConfig(env);
  if (!config.url) return { configured: false, ok: false };
  try {
    const response = await fetch(`${config.url}${HEALTH_PATH}`, { signal: AbortSignal.timeout(timeoutMs) });
    const body = await response.json().catch(() => ({}));
    return { configured: true, ok: response.ok, status: body.status || null, model: body.ollama?.model || null };
  } catch {
    return { configured: true, ok: false, status: 'unreachable' };
  }
}

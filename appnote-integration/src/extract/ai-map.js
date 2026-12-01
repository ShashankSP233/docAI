// Turns the AI service's validated response into AppNote's extraction result,
// and re-checks the arithmetic in application code.
//
// Values read from the page ("printed") and values worked out here
// ("calculated") are kept apart: every message produced by this file's
// arithmetic starts with CALCULATED so a reviewer can tell them apart.

const r2 = (n) => Math.round((n + Number.EPSILON) * 100) / 100;
const money = (n) => r2(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fold = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '');
const val = (field) => (field && field.value !== undefined ? field.value : null);
const numOrNull = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const textOrNull = (v) => (typeof v === 'string' && v.trim() ? v.trim() : null);

/** Absolute or relative tolerance, whichever is looser. */
const close = (a, b, tolAbs, tolPct) => Math.abs(a - b) <= Math.max(tolAbs, Math.abs(b) * tolPct);

export const CALCULATED = 'CALCULATED by AppNote:';

/**
 * Pure arithmetic checks over what was read. Nothing is changed; findings only.
 * @returns {{text: string, itemIndex?: number}[]}
 */
export function checkArithmetic(fields, items, { gstAmount = null } = {}) {
  const findings = [];

  items.forEach((item, index) => {
    const { quantity, rate, amount } = item;
    if (quantity !== null && rate !== null && amount !== null) {
      const expected = quantity * rate;
      if (!close(amount, expected, 1, 0.005)) {
        findings.push({
          itemIndex: index,
          text: `${CALCULATED} line ${item.line_no} quantity × rate is ${money(expected)}, but the quotation prints ${money(amount)}.`,
        });
      }
    }
  });

  const amounts = items.map((i) => i.amount);
  const basic = fields.quoted_basic;
  if (items.length && amounts.every((a) => a !== null) && basic !== null) {
    const sum = amounts.reduce((s, a) => s + a, 0);
    if (!close(sum, basic, 2, 0.005)) {
      findings.push({
        text: `${CALCULATED} the ${items.length} lines add up to ${money(sum)}, but the quotation prints a basic value of ${money(basic)}.`,
      });
    }
  }

  const total = fields.quoted_total;
  if (basic !== null && total !== null) {
    const net = basic - (fields.discount_amount ?? 0);
    const charges = (fields.freight_amount ?? 0) + (fields.other_charges ?? 0);
    const candidates = [];
    if (gstAmount !== null) {
      candidates.push(net + charges + gstAmount);
    } else if (fields.gst_rate !== null && fields.gst_rate !== undefined) {
      const factor = 1 + fields.gst_rate / 100;
      candidates.push((net + charges) * factor, net * factor + charges); // freight taxed / not taxed
    }
    if (candidates.length && !candidates.some((c) => close(c, total, 2, 0.005))) {
      findings.push({
        text: `${CALCULATED} basic value, discount, charges and GST come to ${money(candidates[0])}, but the quotation prints a total of ${money(total)}. How freight and other charges are taxed can explain a difference.`,
      });
    }
  }
  return findings;
}

/** A rough reading-quality score. It is NOT a measure of accuracy. */
export function readingScore({ serviceWarnings, findings, ocrConfidence, itemCount, vendorName }) {
  const trouble = new Set(['ungrounded_value', 'invalid_format', 'line_dropped', 'gstin_checksum_failed',
    'vendor_is_buyer', 'duplicate_line_dropped', 'negative_amount']);
  let score = 85;
  score -= Math.min(40, serviceWarnings.filter((w) => trouble.has(w.code)).length * 8);
  score -= Math.min(45, findings.length * 15);
  if (ocrConfidence !== null && ocrConfidence < 70) score -= 10;
  if (!itemCount) score -= 20;
  if (!vendorName) score -= 10;
  return Math.max(5, Math.min(85, Math.round(score)));
}

const SOURCE_LABEL = { pdf_text: 'PDF text', ocr: 'OCR', vision: 'page image' };

/**
 * @param body validated v1 response (see ai-service.js)
 * @param {{companyName?: string, confidenceFloor?: number}} options
 */
export function mapResponse(body, { companyName = '', confidenceFloor = 45 } = {}) {
  const q = body.quotation;
  const warnings = [];
  const serviceWarnings = body.warnings.map((w) => ({
    code: String(w.code || ''), path: String(w.path || ''), message: String(w.message || ''),
  }));
  for (const w of serviceWarnings) warnings.push(`AI reader: ${w.message}${w.path && w.path !== 'document' ? ` (${w.path.replace(/^quotation\./, '')})` : ''}`);

  const f = {
    vendor_name: textOrNull(val(q.vendor.name)),
    vendor_gstin: textOrNull(val(q.vendor.gstin)),
    vendor_pan: textOrNull(val(q.vendor.pan)),
    quotation_ref: textOrNull(val(q.reference)),
    quotation_date: textOrNull(val(q.date)),
    validity_days: numOrNull(val(q.validity_days)),
    delivery_days: numOrNull(val(q.delivery.days)),
    delivery_text: textOrNull(val(q.delivery.text)),
    delivery_basis: textOrNull(val(q.delivery.basis)),
    advance_percent: numOrNull(val(q.payment.advance_percent)),
    credit_days: numOrNull(val(q.payment.credit_days)),
    retention_percent: numOrNull(val(q.payment.retention_percent)),
    retention_release_days: numOrNull(val(q.payment.retention_release_days)),
    payment_terms_text: textOrNull(val(q.payment.terms_text)),
    discount_amount: numOrNull(val(q.commercials.discount_amount)),
    freight_amount: numOrNull(val(q.commercials.freight_amount)),
    other_charges: numOrNull(val(q.commercials.other_charges)),
    gst_rate: numOrNull(val(q.tax.gst_rate)),
    quoted_basic: numOrNull(val(q.commercials.quoted_basic)),
    quoted_total: numOrNull(val(q.commercials.quoted_total)),
    warranty_text: textOrNull(val(q.warranty_text)),
  };
  const gstAmount = numOrNull(val(q.tax.gst_amount));

  // The company itself is the buyer, never the supplier.
  if (companyName && f.vendor_name && fold(f.vendor_name).includes(fold(companyName))) {
    f.vendor_name = null;
    warnings.push('The reader took the buyer for the supplier. The name was removed; enter the supplier from the quotation.');
  }

  // A combined GST rate is only printed as two halves on many quotations.
  const cgst = numOrNull(val(q.tax.cgst_rate));
  const sgst = numOrNull(val(q.tax.sgst_rate));
  const igst = numOrNull(val(q.tax.igst_rate));
  if (f.gst_rate === null) {
    if (cgst !== null && sgst !== null) {
      f.gst_rate = r2(cgst + sgst);
      warnings.push(`${CALCULATED} the GST rate of ${f.gst_rate}% was added up from CGST ${cgst}% and SGST ${sgst}%; the quotation does not print one combined rate.`);
    } else if (igst !== null) {
      f.gst_rate = igst;
      warnings.push(`${CALCULATED} the GST rate of ${igst}% was taken from the IGST rate printed on the quotation.`);
    }
  } else if (cgst !== null && sgst !== null && !close(cgst + sgst, f.gst_rate, 0.01, 0)) {
    warnings.push(`${CALCULATED} the quotation prints GST ${f.gst_rate}% but its CGST ${cgst}% and SGST ${sgst}% add up to ${r2(cgst + sgst)}%.`);
  }

  const lineWarnings = new Set();
  for (const w of serviceWarnings) {
    const m = w.path.match(/line_items\[(\d+)\]/);
    if (m) lineWarnings.add(Number(m[1]));
  }

  const items = q.line_items.map((item, index) => {
    const mapped = {
      line_no: index + 1,
      description: textOrNull(val(item.description)) || '',
      specification: textOrNull(val(item.specification)),
      part_no: textOrNull(val(item.part_no)),
      hsn_sac: textOrNull(val(item.hsn_sac)),
      quantity: numOrNull(val(item.quantity)),
      unit: textOrNull(val(item.unit)),
      rate: numOrNull(val(item.rate)),
      amount: numOrNull(val(item.amount)),
      gst_rate: numOrNull(val(item.gst_rate)),
    };
    // Anything not printed, or flagged on the way in, is for a person to look at.
    mapped.needs_review = lineWarnings.has(index)
      || mapped.quantity === null || mapped.rate === null || mapped.amount === null;
    return mapped;
  });

  const findings = checkArithmetic(f, items, { gstAmount });
  for (const finding of findings) {
    warnings.push(finding.text);
    if (finding.itemIndex !== undefined) items[finding.itemIndex].needs_review = true;
  }

  const missing = items.filter((i) => i.quantity === null || i.rate === null || i.amount === null).length;
  if (missing) {
    warnings.push(`${missing} line(s) are missing a quantity, rate or amount. Where only some were printed, AppNote may fill the rest in by multiplying; check those lines.`);
  }

  // Where each value was found, kept with the saved reading for the reviewer.
  const evidence = {};
  const note = (key, field) => {
    if (field && field.value !== null && field.value !== undefined) {
      evidence[key] = { printed: field.printed ?? null, page: field.evidence?.page ?? null, snippet: field.evidence?.snippet ?? null };
    }
  };
  note('vendor_name', q.vendor.name); note('vendor_gstin', q.vendor.gstin); note('quotation_ref', q.reference);
  note('quotation_date', q.date); note('validity_days', q.validity_days); note('delivery_days', q.delivery.days);
  note('delivery_basis', q.delivery.basis); note('advance_percent', q.payment.advance_percent);
  note('credit_days', q.payment.credit_days); note('payment_terms_text', q.payment.terms_text);
  note('gst_rate', q.tax.gst_rate); note('quoted_basic', q.commercials.quoted_basic);
  note('quoted_total', q.commercials.quoted_total); note('warranty_text', q.warranty_text);
  const itemEvidence = q.line_items.map((item) => {
    const out = {};
    for (const key of ['description', 'quantity', 'rate', 'amount']) {
      const field = item[key];
      if (field && field.value !== null && field.evidence) out[key] = { page: field.evidence.page, snippet: field.evidence.snippet };
    }
    return out;
  });
  // Stored with the reading (extraction_raw) so it can be shown beside the figures.
  const fields = { ...f, _evidence: evidence, _item_evidence: itemEvidence };

  const ocrConfidence = numOrNull(body.document?.ocr_confidence);
  if (ocrConfidence !== null && ocrConfidence < 70) {
    warnings.push(`The scan itself read poorly (OCR confidence ${ocrConfidence}%). Check every figure against the attached copy.`);
  }
  if (body.document?.text_source === 'vision') {
    warnings.unshift('This quotation was read from the page image because no text could be extracted. None of the values could be checked against document text.');
  }

  const confidence = readingScore({
    serviceWarnings, findings, ocrConfidence, itemCount: items.length, vendorName: f.vendor_name,
  });
  const source = SOURCE_LABEL[body.document?.text_source] || 'document';
  return {
    ok: true,
    source: 'ai',
    method: `Hosted AI reader (${body.model?.name || 'model'}, from ${source})`,
    confidence,
    fields,
    items,
    warnings,
    pageCount: Number(body.document?.page_count) || 0,
    needsManualEntry: confidence < confidenceFloor || !items.length,
  };
}

// Reads a quotation with the hosted AI service and reports either a result or
// a plain-language reason it could not. Never throws, so the caller can fall
// back to the local reader or to manual entry.

import path from 'node:path';
import { extractWithService, AiServiceError } from './ai-service.js';
import { mapResponse } from './ai-map.js';

const IMAGE_EXT = new Set(['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff']);

const isPdfFile = (f) => f.mimeType === 'application/pdf' || path.extname(f.originalName || '').toLowerCase() === '.pdf';
const isImageFile = (f) => (f.mimeType || '').startsWith('image/') || IMAGE_EXT.has(path.extname(f.originalName || '').toLowerCase());

/**
 * @param {{buffer: Buffer, originalName?: string, mimeType?: string}[]} files
 * @returns {Promise<{result: object} | {failure: string, code: string}>}
 */
export async function readWithAiService(files, { env = process.env, confidenceFloor = 45 } = {}) {
  // The service reads one document per request: prefer a PDF, then an image.
  const chosen = files.find(isPdfFile) || files.find(isImageFile);
  if (!chosen) {
    return { failure: 'None of the attached files is a PDF or an image, which is what the AI reader accepts.', code: 'bad_document' };
  }

  let body;
  try {
    body = await extractWithService(chosen, { env, mode: 'auto' });
  } catch (error) {
    if (error instanceof AiServiceError) return { failure: error.message, code: error.code };
    return { failure: 'The AI reader failed unexpectedly.', code: 'unexpected' };
  }

  let result;
  try {
    result = mapResponse(body, { companyName: env.COMPANY_NAME || '', confidenceFloor });
  } catch {
    return { failure: 'The AI reader’s answer could not be interpreted.', code: 'bad_response' };
  }

  const unread = files.length - 1;
  if (unread > 0) {
    result.warnings.push(`Only one attached file was read by the AI reader. The other ${unread} file(s) were not read; check them by hand.`);
  }
  return { result };
}

# Applying the AppNote integration (by hand)

Nothing in this folder has been applied to AppNote. AppNote is untouched.
When you are ready, these are the only changes it needs. Nothing in the quotation
routes, the database schema, the review screen or the approval-note flow changes.

## 1. Copy three files into AppNote

```
appnote-integration\src\extract\ai-service.js  ->  AppNote\src\extract\
appnote-integration\src\extract\ai-map.js      ->  AppNote\src\extract\
appnote-integration\src\extract\ai-reader.js   ->  AppNote\src\extract\
appnote-integration\test\ai-extraction.test.js ->  AppNote\test\
```

`npm test` in AppNote already runs `test/*.test.js`, so the new test is picked up.
The tests use a stub HTTP server and need no database, model or service. They also
run here, on their own: `cd appnote-integration && npm test`.

## 2. Edit `AppNote\src\extract\index.js` (three small edits)

**a)** Add two imports under the existing ones:

```js
import { readWithAiService } from './ai-reader.js';
import { readConfig as readAiConfig } from './ai-service.js';
```

**b)** Update the mode comment:

```js
/** auto | text | ocr | ai | off */
```

**c)** In `extractFromFiles`, directly after the `if (!files || !files.length) { ... }` block
and before `const attempts = [];`, add:

```js
  // --- Hosted AI reader, with fallback --------------------------------------
  if (mode === 'ai') {
    const outcome = await readWithAiService(files, { confidenceFloor: CONFIDENCE_FLOOR });
    if (outcome.result) return outcome.result;

    // Only the failure code is logged: never document content or the key.
    console.warn(`[extract] AI reader not used (${outcome.code}).`);
    const reason = `The AI reader could not be used: ${outcome.failure}`;
    if (readAiConfig().fallback === 'manual') {
      return emptyResult(`${reason} Enter the figures from the attached copy.`);
    }
    const local = await extractFromFiles(files, { mode: 'auto' });
    local.warnings = [`${reason} The built-in reader was used instead.`, ...(local.warnings || [])];
    return local;
  }
```

Everything else in `index.js` stays exactly as it is.

## 3. AppNote `.env`

```
EXTRACTION_MODE=ai
EXTRACTION_SERVICE_URL=http://<service-host>:8700
EXTRACTION_SERVICE_KEY=<one of the service's QUOTATION_SERVICE_API_KEYS>
# Optional
EXTRACTION_SERVICE_TIMEOUT_MS=330000     # CPU inference is slow; keep above the service's own limits
EXTRACTION_SERVICE_CONCURRENCY=1         # documents sent to the service at once
EXTRACTION_SERVICE_FALLBACK=local        # local = built-in reader if the service fails; manual = manual entry
```

`COMPANY_NAME` (already in AppNote's `.env`) is sent to the service as the buyer, so the
company is never mistaken for the supplier.

## How it behaves

- `ai` mode sends the first PDF (else image) of a quotation to the service. If the service
  is down, slow, rejects the key, or returns anything that is not the documented v1 shape,
  AppNote falls back to the existing reader (or manual entry), with the reason shown in the
  review warnings.
- Values from the service are saved exactly like any other reading
  (`source = 'ai'`, `extraction_status = 'extracted'`). A person still reviews and confirms
  each quotation before the note can be submitted; nothing is treated as verified.
- AppNote recalculates line amounts, line sums, GST and the grand total itself. Differences
  appear as warnings beginning `CALCULATED by AppNote:` and flag the lines for review.
  Printed values and calculated values are never mixed.
- Where each value was found (page and the line of text) is saved with the reading inside
  `extraction_raw` (`fields._evidence`, `fields._item_evidence`). The review screen does not
  display it yet; that is a separate UI change.
- No document text, extracted values, filenames or the API key are logged.

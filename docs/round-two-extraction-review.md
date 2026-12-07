# Round 2: docAI extraction review

Use this alongside AppNote's `docs/round-two-internal-review.md` when a finding
concerns quotation reading.

For each extraction issue, record the AppNote quotation reference, input type
(text PDF, scan, or photo), AppNote extraction source, docAI model name, prompt
revision, corrected field or line, and what you observed about the source. Do not
copy full quotation text or sensitive vendor details into review notes.

Separate these cases:

- The source image or PDF itself is unclear.
- OCR did not read the printed text correctly.
- The model copied the wrong value despite readable evidence.
- Validation rejected or normalized a value incorrectly.
- AppNote mapped a valid service response into the wrong field.

Do not treat one correction as sufficient evidence to change the prompt or model.
Group recurring cases, prepare representative examples, and compare a candidate
prompt/model against held-back quotations. Record the intended improvement and
the measured outcome before promoting a change.

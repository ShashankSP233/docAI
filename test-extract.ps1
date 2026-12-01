# Sends one quotation to the running service and prints what AppNote would receive.
#     powershell -ExecutionPolicy Bypass -File .\test-extract.ps1 -File "C:\path\to\quotation.pdf"
#     Add -Mode ocr to force OCR over every page of a mixed or image-heavy PDF.
#
# The full response is saved to last-result.json in this folder (it contains the quotation's
# content, so keep it private; it is excluded from git).

param(
    [Parameter(Mandatory = $true)][string]$File,
    [ValidateSet("auto", "text", "ocr")][string]$Mode = "auto",
    [string]$Buyer = "Dharti Dredging & Infrastructure Limited",
    [string]$Url = "http://127.0.0.1:8700"
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path $File)) { Write-Host "File not found: $File"; exit 1 }
if (-not (Test-Path ".env")) { Write-Host "No .env file. Run setup-windows.ps1 first."; exit 1 }

$line = Get-Content ".env" | Where-Object { $_ -match "^QUOTATION_SERVICE_API_KEYS=" } | Select-Object -First 1
$key = (($line -replace "^QUOTATION_SERVICE_API_KEYS=", "") -split ",")[0].Trim()
if (-not $key) { Write-Host "No API key in .env"; exit 1 }

$out = Join-Path $PSScriptRoot "last-result.json"
Write-Host "Sending the quotation in '$Mode' mode. On a CPU this can take several minutes..."
$timer = [Diagnostics.Stopwatch]::StartNew()
& curl.exe -s -S -X POST "$Url/v1/quotations/extract" `
    -H "Authorization: Bearer $key" `
    -F "file=@$File" -F "buyer_hint=$Buyer" -F "mode=$Mode" `
    --max-time 720 -o $out -w "HTTP status: %{http_code}`n"
$timer.Stop()
if ($LASTEXITCODE -ne 0) { Write-Host "The request failed. Is the service running (start-service.ps1)?"; exit 1 }

$r = Get-Content $out -Raw | ConvertFrom-Json
if ($r.error) {
    Write-Host ""
    Write-Host "The service reported an error: $($r.error.code)"
    Write-Host $r.error.message
    exit 1
}

$q = $r.quotation
function Show($label, $field) {
    $printed = if ($null -ne $field.printed) { "   (printed: $($field.printed))" } else { "" }
    Write-Host ("{0,-22} {1}{2}" -f $label, $field.value, $printed)
}
Write-Host ""
Write-Host "Read from: $($r.document.text_source)   pages: $($r.document.pages_processed)   model: $($r.model.name)"
Write-Host ("Time: model {0:N0}s, total {1:N0}s" -f ($r.timing_ms.model / 1000), ($r.timing_ms.total / 1000))
Write-Host "--- Everything below is UNVERIFIED. Compare it with the original. ---"
Show "Vendor" $q.vendor.name
Show "Vendor GSTIN" $q.vendor.gstin
Show "Quotation ref" $q.reference
Show "Date" $q.date
Show "Validity (days)" $q.validity_days
Show "Delivery (days)" $q.delivery.days
Show "Delivery basis" $q.delivery.basis
Show "Advance %" $q.payment.advance_percent
Show "Credit (days)" $q.payment.credit_days
Show "GST rate" $q.tax.gst_rate
Show "Basic total" $q.commercials.quoted_basic
Show "Freight" $q.commercials.freight_amount
Show "Grand total" $q.commercials.quoted_total
Show "Warranty" $q.warranty_text
Write-Host ""
Write-Host "Line items: $($q.line_items.Count)"
foreach ($item in $q.line_items) {
    Write-Host ("  {0}. {1} | qty {2} {3} | rate {4} | amount {5}" -f $item.line_no, $item.description.value,
        $item.quantity.value, $item.unit.value, $item.rate.value, $item.amount.value)
}
Write-Host ""
if ($r.warnings.Count -gt 0) {
    Write-Host "Warnings ($($r.warnings.Count)):"
    foreach ($w in $r.warnings) { Write-Host "  - [$($w.code)] $($w.message)" }
} else {
    Write-Host "No warnings."
}
Write-Host ""
Write-Host "Full response saved to: $out"

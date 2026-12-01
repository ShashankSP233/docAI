# One-time setup for the quotation extraction service on Windows.
#
# Run from PowerShell, in this folder:
#     powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1
#
# What it does (it asks before installing anything):
#   1. checks for Python, Tesseract OCR and Ollama, and offers to install missing ones with winget
#   2. creates a private Python environment (.venv) and installs the service's packages
#   3. creates .env with a freshly generated API key
#   4. downloads the language model into Ollama
# It does not touch AppNote.

param([string]$Model = "qwen2.5:3b-instruct")

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Have($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

function Offer-Install($name, $wingetId, $url) {
    Write-Host "[..] $name was not found."
    if (Have "winget") {
        $answer = Read-Host "     Install $name with winget now? (y/n)"
        if ($answer -eq "y") {
            winget install --id $wingetId -e --accept-package-agreements --accept-source-agreements
            return $true
        }
    }
    Write-Host "     Install it from $url"
    return $true
}

$needRestart = $false

# --- Python ------------------------------------------------------------------
$python = $null
if (Have "py") { $python = "py -3" } elseif (Have "python") { $python = "python" }
if ($python) { Write-Host "[ok] Python found" }
else { $needRestart = Offer-Install "Python 3.10 or newer" "Python.Python.3.12" "https://www.python.org/downloads/" }

# --- Tesseract (reads scans and photos) ---------------------------------------
$tesseractExe = "C:\Program Files\Tesseract-OCR\tesseract.exe"
if ((Have "tesseract") -or (Test-Path $tesseractExe)) { Write-Host "[ok] Tesseract OCR found" }
else {
    Write-Host "     (Tesseract is only needed for scanned quotations and photos.)"
    if (Offer-Install "Tesseract OCR" "UB-Mannheim.TesseractOCR" "https://github.com/UB-Mannheim/tesseract/wiki") { $needRestart = $true }
}

# --- Ollama -------------------------------------------------------------------
if (Have "ollama") { Write-Host "[ok] Ollama found" }
else { $needRestart = Offer-Install "Ollama" "Ollama.Ollama" "https://ollama.com/download" }

if ($needRestart -or -not $python -or -not (Have "ollama")) {
    Write-Host ""
    Write-Host "Something was just installed (or is still missing)."
    Write-Host "Close this window, open a NEW PowerShell window, and run this script again."
    exit 0
}

# --- Python environment --------------------------------------------------------
if (-not (Test-Path ".venv")) {
    Write-Host "[..] Creating the Python environment"
    Invoke-Expression "$python -m venv .venv"
}
Write-Host "[..] Installing the service's packages"
& .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
Write-Host "[ok] Packages installed"

# --- Settings and API key -----------------------------------------------------
if (-not (Test-Path ".env")) {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $key = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")
    $text = Get-Content ".env.example" -Raw
    $text = $text -replace "(?m)^QUOTATION_SERVICE_API_KEYS=.*$", "QUOTATION_SERVICE_API_KEYS=$key"
    $text = $text -replace "(?m)^QUOTATION_SERVICE_MODEL=.*$", "QUOTATION_SERVICE_MODEL=$Model"
    $text = $text -replace "(?m)^QUOTATION_SERVICE_KEEP_ALIVE=.*$", "QUOTATION_SERVICE_KEEP_ALIVE=4h"
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot ".env"), $text, (New-Object Text.UTF8Encoding $false))
    Write-Host "[ok] Created .env with a new API key"
    Write-Host ""
    Write-Host "     Your API key (AppNote will need this as EXTRACTION_SERVICE_KEY):"
    Write-Host "     $key"
    Write-Host ""
} else {
    Write-Host "[ok] .env already exists - left unchanged"
}

# --- Model --------------------------------------------------------------------
& ollama list *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[..] Starting Ollama"
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 6
}
Write-Host "[..] Downloading the model '$Model' (about 2 GB; this can take a while)"
& ollama pull $Model
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "The model download failed. If the name was not found, try:  .\setup-windows.ps1 -Model qwen2.5:3b"
    exit 1
}

Write-Host ""
Write-Host "Setup finished. Next:"
Write-Host "  1. Start the service:   powershell -ExecutionPolicy Bypass -File .\start-service.ps1"
Write-Host "  2. In a second window:  powershell -ExecutionPolicy Bypass -File .\test-extract.ps1 -File C:\path\to\a\quotation.pdf"

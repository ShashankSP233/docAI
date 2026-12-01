# Starts the quotation extraction service in this window. Press Ctrl+C to stop it.
#     powershell -ExecutionPolicy Bypass -File .\start-service.ps1
#
# Ollama must be running too (it normally starts with Windows after it is installed).

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "The Python environment is missing. Run setup-windows.ps1 first."
    exit 1
}
if (-not (Test-Path ".env")) {
    Write-Host "No .env file. Run setup-windows.ps1 first."
    exit 1
}

# Tesseract's installer does not always add itself to PATH.
$tesseractDir = "C:\Program Files\Tesseract-OCR"
if ((Test-Path $tesseractDir) -and ($env:Path -notlike "*$tesseractDir*")) {
    $env:Path = "$tesseractDir;$env:Path"
}

& ollama list *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Ollama is not answering. Starting it..."
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 6
}

Write-Host "Starting the service on http://127.0.0.1:8700  (Ctrl+C to stop)"
& .\.venv\Scripts\python.exe -m quotation_service

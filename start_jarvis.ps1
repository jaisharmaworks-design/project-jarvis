Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "       STARTING JARVIS ENVIRONMENT" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

# Use the venv python directly (avoids broken Activate.ps1 after folder moves)
Set-Location $PSScriptRoot
& ".\venv_stable\Scripts\python.exe" jarvis.py

# Keep terminal open if there's an error
Read-Host -Prompt "Press Enter to exit..."

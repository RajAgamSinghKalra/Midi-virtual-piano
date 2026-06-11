Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$rootResolved = (Resolve-Path -LiteralPath $root).Path

function Remove-RepoPath {
    param([Parameter(Mandatory=$true)][string]$Path)
    $candidate = [IO.Path]::GetFullPath((Join-Path $root $Path))
    $rootPrefix = $rootResolved.TrimEnd('\') + '\'
    if ($candidate -ne $rootResolved -and -not $candidate.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to delete outside repository: $candidate"
    }
    Remove-Item -LiteralPath $candidate -Recurse -Force -ErrorAction SilentlyContinue
}

function Invoke-WithRetry {
    param(
        [Parameter(Mandatory=$true)][scriptblock]$Action,
        [int]$Attempts = 6,
        [int]$DelaySeconds = 2
    )
    for ($i = 1; $i -le $Attempts; $i++) {
        try {
            & $Action
            return
        } catch {
            if ($i -eq $Attempts) {
                throw
            }
            Start-Sleep -Seconds $DelaySeconds
        }
    }
}

function Assert-ReadableFile {
    param([Parameter(Mandatory=$true)][string]$Path)
    try {
        $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $stream.Dispose()
    } catch {
        throw @"
Release file exists but Windows denied read access:
$Path

PyInstaller finished, but the release zip/hash step cannot continue because this
machine blocked reading the unsigned generated EXE. Check Windows Security,
Controlled folder access, antivirus quarantine/history, or build from a clean
GitHub Actions runner.

Original error: $($_.Exception.Message)
"@
    }
}

function Test-EnvFlag {
    param([Parameter(Mandatory=$true)][string]$Name)
    $value = [Environment]::GetEnvironmentVariable($Name)
    return $value -and $value.ToLowerInvariant() -in @("1", "true", "yes", "on")
}

function Find-SignTool {
    $cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    $kitsRoot = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
    if (Test-Path -LiteralPath $kitsRoot) {
        $candidate = Get-ChildItem -LiteralPath $kitsRoot -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match "\\x64\\signtool\.exe$" } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($candidate) {
            return $candidate.FullName
        }
    }
    return $null
}

function Invoke-CodeSigning {
    param([Parameter(Mandatory=$true)][string]$Path)

    $requireSigning = Test-EnvFlag "VP_AUTOPLAYER_REQUIRE_SIGNING"
    $pfxBase64 = [Environment]::GetEnvironmentVariable("VP_AUTOPLAYER_SIGN_PFX_BASE64")
    $pfxPassword = [Environment]::GetEnvironmentVariable("VP_AUTOPLAYER_SIGN_PFX_PASSWORD")
    $timestampUrl = [Environment]::GetEnvironmentVariable("VP_AUTOPLAYER_TIMESTAMP_URL")
    if (-not $timestampUrl) {
        $timestampUrl = "http://timestamp.digicert.com"
    }

    if (-not $pfxBase64 -or -not $pfxPassword) {
        if ($requireSigning) {
            throw "Code signing is required for this build, but VP_AUTOPLAYER_SIGN_PFX_BASE64 or VP_AUTOPLAYER_SIGN_PFX_PASSWORD is missing."
        }
        Write-Warning "Unsigned development build. Label public unsigned releases clearly and include SHA256SUMS.txt. Set signing secrets and VP_AUTOPLAYER_REQUIRE_SIGNING=1 when a certificate is available."
        return "Unsigned development build"
    }

    $signTool = Find-SignTool
    if (-not $signTool) {
        if ($requireSigning) {
            throw "signtool.exe was not found. Install the Windows SDK or use a Windows runner with signtool available."
        }
        Write-Warning "signtool.exe not found; leaving development build unsigned."
        return "Unsigned development build"
    }

    $pfxPath = Join-Path $env:TEMP ("vp-autoplayer-signing-" + [guid]::NewGuid().ToString() + ".pfx")
    try {
        [IO.File]::WriteAllBytes($pfxPath, [Convert]::FromBase64String($pfxBase64))
        & $signTool sign /fd SHA256 /f $pfxPath /p $pfxPassword /tr $timestampUrl /td SHA256 $Path
        if ($LASTEXITCODE -ne 0) {
            throw "signtool sign failed with exit code $LASTEXITCODE."
        }
        $signature = Get-AuthenticodeSignature -LiteralPath $Path
        if ($signature.Status -ne "Valid") {
            throw "Authenticode signature verification failed: $($signature.Status) $($signature.StatusMessage)"
        }
        return "Signed: $($signature.SignerCertificate.Subject)"
    } finally {
        Remove-Item -LiteralPath $pfxPath -Force -ErrorAction SilentlyContinue
    }
}

$env:QT_QPA_PLATFORM = "offscreen"
$env:VP_AUTOPLAYER_DISABLE_HOTKEYS = "1"
$env:VP_AUTOPLAYER_DATA_DIR = Join-Path $env:TEMP ("midi-virtual-piano-build-" + [guid]::NewGuid().ToString())

$cleanPath = @()
foreach ($part in ($env:PATH -split [IO.Path]::PathSeparator)) {
    $lower = $part.ToLowerInvariant()
    if ($lower.Contains("anaconda") -or $lower.Contains("miniconda") -or $lower.Contains("\conda")) {
        continue
    }
    $cleanPath += $part
}
$env:PATH = ($cleanPath -join [IO.Path]::PathSeparator)

py -3.11 -m pip install -r requirements.txt
py -3.11 -m unittest discover -s tests

Remove-RepoPath "build\release"
Remove-RepoPath "build\pyinstaller"
Remove-RepoPath "build\pyinstaller-work"
Remove-RepoPath "build\dist"
Remove-RepoPath "dist"

py -3.11 -m PyInstaller --noconfirm --clean --distpath build\release --workpath build\pyinstaller gui.spec

$releaseDir = Join-Path $root "build\release\Midi-virtual-piano"
$exe = Join-Path $releaseDir "MidiVirtualPiano.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    throw "Missing release executable: $exe"
}
Assert-ReadableFile -Path $exe
$signingStatus = Invoke-CodeSigning -Path $exe
Assert-ReadableFile -Path $exe

$qtCore = Get-ChildItem -LiteralPath $releaseDir -Recurse -Filter "Qt6Core.dll" | Select-Object -First 1
$platformPlugin = Get-ChildItem -LiteralPath $releaseDir -Recurse -Filter "qwindows.dll" | Select-Object -First 1
if (-not $qtCore -or -not $platformPlugin) {
    throw "Qt DLL sanity check failed. Qt6Core.dll or qwindows.dll is missing."
}

$zipPath = Join-Path $root "build\Midi-virtual-piano-release.zip"
Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue
Invoke-WithRetry -Action {
    Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue
    Compress-Archive -LiteralPath $releaseDir -DestinationPath $zipPath -Force -ErrorAction Stop
}

$hashFile = Join-Path $root "build\SHA256SUMS.txt"
$exeHash = Get-FileHash -Algorithm SHA256 -LiteralPath $exe
$zipHash = Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath
@(
    "$($exeHash.Hash.ToLowerInvariant())  build/release/Midi-virtual-piano/MidiVirtualPiano.exe",
    "$($zipHash.Hash.ToLowerInvariant())  build/Midi-virtual-piano-release.zip"
) | Set-Content -LiteralPath $hashFile -Encoding UTF8

Write-Host "Release executable: $exe"
Write-Host "Release zip: $zipPath"
Write-Host "SHA256 sums: $hashFile"
Write-Host "Signing: $signingStatus"

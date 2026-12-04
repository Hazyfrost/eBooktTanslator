<#
.SYNOPSIS
    Unified CLI build script for Windows and Android editions of Ebook Translator.

.EXAMPLES
    .\build_release.ps1 -Target windows
    .\build_release.ps1 -Target android -Abi arm64-v8a
    .\build_release.ps1 -Target android -Abi all
    .\build_release.ps1 -Target all -PackageZip
    .\build_release.ps1 -Target windows -RebuildHost -SkipTests
#>
param(
    [ValidateSet("windows", "android", "all")]
    [string]$Target = "all",

    [ValidateSet("arm64-v8a", "x86_64", "all")]
    [string]$Abi = "arm64-v8a",

    [switch]$RebuildHost,
    [switch]$PackageZip,
    [switch]$SkipTests,
    [switch]$SkipSync
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $Py = "python"
}

function Write-Step([string]$Msg) {
    Write-Host "`n==> $Msg" -ForegroundColor Cyan
}

# 1. Pre-flight sync & compile check
if (-not $SkipSync) {
    Write-Step "Syncing shared Python backend (app/ -> mobile-offline/) and running smoke test"
    & $Py (Join-Path $Root "scripts\sync_android.py")
    if ($LASTEXITCODE -ne 0) { throw "sync_android.py failed" }
}

Write-Step "Checking Python bytecode compilation"
& $Py -m compileall -q (Join-Path $Root "app") (Join-Path $Root "mobile-offline\app\src\main\python\app")
if ($LASTEXITCODE -ne 0) { throw "compileall failed" }

if (-not $SkipTests) {
    Write-Step "Running offline baseline verification (workflow / speed / formats)"
    foreach ($script in @("verify_workflow.py", "verify_speed.py", "verify_formats.py")) {
        Write-Host "  Running $script ..."
        & $Py (Join-Path $Root "scripts\$script")
        if ($LASTEXITCODE -ne 0) { throw "$script failed" }
    }
}

# 2. Windows build
if ($Target -eq "windows" -or $Target -eq "all") {
    if ($RebuildHost) {
        Write-Step "Rebuilding Windows WebView2 native host (native_window/build_host.py)"
        & $Py (Join-Path $Root "native_window\build_host.py")
        if ($LASTEXITCODE -ne 0) { throw "native_window/build_host.py failed" }
    }

    Write-Step "Building Windows launcher exe (build_exe.py)"
    & $Py (Join-Path $Root "build_exe.py")
    if ($LASTEXITCODE -ne 0) { throw "build_exe.py failed" }

    if ($PackageZip) {
        Write-Step "Packaging self-contained Windows release folder + zip (scripts/package_release.py)"
        & $Py (Join-Path $Root "scripts\package_release.py")
        if ($LASTEXITCODE -ne 0) { throw "package_release.py failed" }
    }
}

# 3. Android build
if ($Target -eq "android" -or $Target -eq "all") {
    $abis = if ($Abi -eq "all") { @("arm64-v8a", "x86_64") } else { @($Abi) }
    $apkScript = Join-Path $Root "mobile-offline\build_apk.ps1"
    foreach ($a in $abis) {
        Write-Step "Building Android offline APK ($a)"
        & powershell -NoProfile -ExecutionPolicy Bypass -File $apkScript -Abi $a
        if ($LASTEXITCODE -ne 0) { throw "Android build failed for $a" }
    }
}

Write-Step "Build finished!"
if ($Target -eq "windows" -or $Target -eq "all") {
    $exe = Join-Path $Root "电子书翻译台.exe"
    if (Test-Path $exe) { Write-Host "  Windows Launcher: $exe" -ForegroundColor Green }
    if ($PackageZip) {
        Get-ChildItem (Join-Path $Root "release") -Filter "ebook-translator-*.zip" -ErrorAction SilentlyContinue |
            ForEach-Object { Write-Host "  Windows Zip:      $($_.FullName)" -ForegroundColor Green }
    }
}
if ($Target -eq "android" -or $Target -eq "all") {
    Get-ChildItem (Join-Path $Root "release") -Filter "ebook-translator-offline-*.apk" -ErrorAction SilentlyContinue |
        ForEach-Object { Write-Host "  Android APK:      $($_.FullName)" -ForegroundColor Green }
}

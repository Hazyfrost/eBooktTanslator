param([ValidateSet("arm64-v8a","x86_64")]$Abi = "arm64-v8a")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Sdk = "C:\Users\Chirnelle\AndroidPort\sdk"
$Jdk = (Get-ChildItem "C:\Users\Chirnelle\AndroidPort\jdk" -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName "bin\javac.exe") } |
        Select-Object -First 1).FullName
$env:JAVA_HOME = $Jdk
$env:PATH = "$Jdk\bin;$env:PATH"
$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
& "C:\Users\Chirnelle\AndroidPort\gradle-8.9\bin\gradle.bat" `
  -p (Join-Path $PSScriptRoot ".") :app:assembleDebug --no-daemon "-PtargetAbi=$Abi"
if ($LASTEXITCODE -ne 0) { throw "Gradle failed" }
$suffix = if ($Abi -eq "arm64-v8a") { "arm64" } else { "x86_64" }
$out = Join-Path $Root "release\ebook-translator-offline-$suffix-0.1.2.apk"
Copy-Item (Join-Path $PSScriptRoot "app\build\outputs\apk\debug\app-debug.apk") $out -Force
Write-Host "APK:" $out

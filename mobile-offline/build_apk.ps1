param([ValidateSet("arm64-v8a","x86_64")]$Abi = "arm64-v8a")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Sdk = if ($env:ANDROID_SDK_ROOT) { $env:ANDROID_SDK_ROOT } else { Join-Path $env:USERPROFILE "AndroidPort\sdk" }
$JdkHome = if ($env:JAVA_HOME) { $env:JAVA_HOME } else { Join-Path $env:USERPROFILE "AndroidPort\jdk" }
$Jdk = (Get-ChildItem $JdkHome -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName "bin\javac.exe") } |
        Select-Object -First 1).FullName
$env:JAVA_HOME = $Jdk
$env:PATH = "$Jdk\bin;$env:PATH"
$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
$GradleHome = if ($env:GRADLE_HOME) { $env:GRADLE_HOME } else { Join-Path $env:USERPROFILE "AndroidPort\gradle-8.9" }
& (Join-Path $GradleHome "bin\gradle.bat") `
  -p (Join-Path $PSScriptRoot ".") :app:assembleDebug --no-daemon "-PtargetAbi=$Abi"
if ($LASTEXITCODE -ne 0) { throw "Gradle failed" }
$suffix = if ($Abi -eq "arm64-v8a") { "arm64" } else { "x86_64" }
$out = Join-Path $Root "release\ebook-translator-offline-$suffix-0.1.0.apk"
Copy-Item (Join-Path $PSScriptRoot "app\build\outputs\apk\debug\app-debug.apk") $out -Force
Write-Host "APK:" $out

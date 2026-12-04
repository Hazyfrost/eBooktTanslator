$ErrorActionPreference = "Stop"
$Project = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Sdk = if ($env:ANDROID_SDK_ROOT) { $env:ANDROID_SDK_ROOT } else { Join-Path $env:USERPROFILE "AndroidPort\sdk" }
$JdkHome = if ($env:JAVA_HOME) { $env:JAVA_HOME } else { Join-Path $env:USERPROFILE "AndroidPort\jdk" }
$Jdk = (Get-ChildItem $JdkHome -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName "bin\javac.exe") } |
        Select-Object -First 1).FullName
$AndroidJar = Join-Path $Sdk "platforms\android-35\android.jar"
$BuildTools = Join-Path $Sdk "build-tools\35.0.0"
$Src = Join-Path $PSScriptRoot "android\src"
$Manifest = Join-Path $PSScriptRoot "android\AndroidManifest.xml"
$Build = Join-Path $PSScriptRoot "build"
$Classes = Join-Path $Build "classes"
$ResZip = Join-Path $Build "resources.zip"
$Dex = Join-Path $Build "dex"
$Unsigned = Join-Path $Build "mobile-unsigned.apk"
$Aligned = Join-Path $Build "mobile-aligned.apk"
$Final = Join-Path $Project "release\ebook-translator-mobile-0.1.0.apk"
$Keystore = Join-Path $Build "debug.keystore"

New-Item -ItemType Directory -Force -Path $Build, $Classes, $Dex, (Split-Path $Final) | Out-Null
Remove-Item -Recurse -Force $Classes,$Dex -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $Classes,$Dex | Out-Null
if (!(Test-Path $Keystore)) {
  & (Join-Path $Jdk "bin\keytool.exe") -genkeypair -v -keystore $Keystore `
    -storepass android -keypass android -alias androiddebugkey `
    -dname "CN=Android Debug,O=Android,C=US" -keyalg RSA -keysize 2048 -validity 10000 | Out-Null
}

$res = Join-Path $PSScriptRoot "android\res"
if (Test-Path $res) {
  & (Join-Path $BuildTools "aapt2.exe") compile --dir $res -o $ResZip
  if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed" }
}
$javaFiles = Get-ChildItem $Src -Recurse -Filter *.java | ForEach-Object { $_.FullName }
& (Join-Path $Jdk "bin\javac.exe") -source 8 -target 8 -encoding UTF-8 `
  -bootclasspath $AndroidJar -classpath $AndroidJar -d $Classes $javaFiles
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

$classFiles = Get-ChildItem $Classes -Recurse -Filter *.class | ForEach-Object { $_.FullName }
& (Join-Path $BuildTools "d8.bat") --lib $AndroidJar --min-api 26 --output $Dex $classFiles
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

$linkArgs = @("link", "-o", $Unsigned, "-I", $AndroidJar, "--manifest", $Manifest,
  "--min-sdk-version", "26", "--target-sdk-version", "35",
  "--version-code", "1", "--version-name", "0.1.0")
if (Test-Path $ResZip) { $linkArgs += @("-R", $ResZip) }
& (Join-Path $BuildTools "aapt2.exe") @linkArgs
if ($LASTEXITCODE -ne 0) { throw "aapt2 failed" }

& (Join-Path $Jdk "bin\jar.exe") uf $Unsigned -C $Dex classes.dex
if ($LASTEXITCODE -ne 0) { throw "jar failed" }
& (Join-Path $BuildTools "zipalign.exe") -f 4 $Unsigned $Aligned
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }
& (Join-Path $BuildTools "apksigner.bat") sign --ks $Keystore --ks-pass pass:android `
  --key-pass pass:android --out $Final $Aligned
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }
Write-Host "APK:" $Final

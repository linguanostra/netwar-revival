param(
    [string]$Version = "1.0.0",
    [string]$Python = "python",
    [switch]$SkipShim
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$CacheDir = Join-Path $RootDir "build\cache"
$DdrawOutDir = Join-Path $RootDir "build\windows_ddraw"
$DistDir = Join-Path $RootDir "dist"
$ShimDll = Join-Path $RootDir "shim\wsock32.dll"

New-Item -ItemType Directory -Force -Path $CacheDir, $DdrawOutDir, $DistDir | Out-Null

Write-Host "==> [1/5] Checking 32-bit wsock32.dll redirect shim..."
if (-not $SkipShim) {
    $mingw = Get-Command i686-w64-mingw32-gcc -ErrorAction SilentlyContinue
    if (-not $mingw) {
        $mingw = Get-Command gcc -ErrorAction SilentlyContinue
    }
    if ($mingw) {
        Push-Location (Join-Path $RootDir "shim")
        try {
            & $mingw.Source -O2 -Wall -Wextra -Werror -shared "-Wl,--enable-stdcall-fixup" -o wsock32.dll wsock32_proxy.c wsock32.def -lws2_32 -luser32
            if ($LASTEXITCODE -ne 0) {
                throw "Failed to compile shim/wsock32.dll"
            }
        } finally {
            Pop-Location
        }
    } elseif (-not (Test-Path $ShimDll)) {
        throw "MinGW compiler not found and $ShimDll does not exist. Build shim/wsock32.dll first or pass -SkipShim with a prebuilt DLL."
    }
}
if (-not (Test-Path $ShimDll)) {
    throw "Required shim DLL not found at $ShimDll"
}

Write-Host "==> [2/5] Resolving & downloading cnc-ddraw..."
$DdrawZip = Join-Path $CacheDir "cnc-ddraw.zip"
if (-not (Test-Path $DdrawZip)) {
    $headers = @{ "User-Agent" = "netwar-revival" }
    $release = Invoke-RestMethod -Uri "https://api.github.com/repos/FunkyFr3sh/cnc-ddraw/releases/latest" -Headers $headers
    $asset = $release.assets | Where-Object { $_.name -eq "cnc-ddraw.zip" } | Select-Object -First 1
    if (-not $asset) {
        throw "Failed to resolve cnc-ddraw.zip release URL"
    }
    Write-Host "Downloading $($asset.browser_download_url) ..."
    $tmpZip = "$DdrawZip.tmp"
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $tmpZip -Headers $headers
    Move-Item -Force $tmpZip $DdrawZip
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [System.IO.Compression.ZipFile]::OpenRead($DdrawZip)
try {
    $entry = $archive.Entries | Where-Object { $_.FullName -eq "ddraw.dll" } | Select-Object -First 1
    if (-not $entry) {
        throw "ddraw.dll not found inside $DdrawZip"
    }
    $ddrawDllOut = Join-Path $DdrawOutDir "ddraw.dll"
    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $ddrawDllOut, $true)
} finally {
    $archive.Dispose()
}

Write-Host "==> [3/5] Generating Windows application icon..."
$IconPath = Join-Path $RootDir "build\AppIcon.ico"
& $Python (Join-Path $RootDir "scripts\generate_icon.py") $IconPath
if ($LASTEXITCODE -ne 0) {
    throw "Icon generation failed"
}

Write-Host "==> [4/5] Bundling netWAR.exe with PyInstaller..."
$PyInstallerDist = Join-Path $RootDir "build\pyinstaller_dist"
$PyInstallerWork = Join-Path $RootDir "build\pyinstaller_work"
$BuildSpecDir = Join-Path $RootDir "build"

$pyArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onedir",
    "--windowed",
    "--name", "netWAR",
    "--icon", $IconPath,
    "--paths", (Join-Path $RootDir "runner"),
    "--paths", (Join-Path $RootDir "server"),
    "--hidden-import", "arena_server",
    "--hidden-import", "bots",
    "--hidden-import", "chat_server",
    "--hidden-import", "mapdata",
    "--hidden-import", "master_server",
    "--hidden-import", "protocol",
    "--hidden-import", "storage",
    "--hidden-import", "tracing",
    "--hidden-import", "extractor",
    "--add-data", "$ShimDll;shim",
    "--add-data", "$(Join-Path $DdrawOutDir 'ddraw.dll');ddraw",
    "--add-data", "$(Join-Path $RootDir 'ddraw\ddraw.ini');ddraw",
    "--distpath", $PyInstallerDist,
    "--workpath", $PyInstallerWork,
    "--specpath", $BuildSpecDir,
    (Join-Path $RootDir "runner\launcher.py")
)
& $Python @pyArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed"
}

Write-Host "==> [5/5] Creating portable Windows ZIP and SHA-256 checksum..."
$BundleDir = Join-Path $PyInstallerDist "netWAR"
$ZipName = "netWAR-$Version-windows.zip"
$ZipPath = Join-Path $DistDir $ZipName
if (Test-Path $ZipPath) {
    Remove-Item -Force $ZipPath
}
Compress-Archive -Path $BundleDir -DestinationPath $ZipPath -Force

$Hash = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLower()
"$Hash  $ZipName" | Set-Content -Path "$ZipPath.sha256" -Encoding ASCII

Write-Host "Done! Built Windows package: $ZipPath"
Write-Host "SHA-256: $Hash"

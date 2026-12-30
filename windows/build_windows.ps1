# build_windows.ps1 - reproducible native-Windows build of the samples2djidroneid pipeline
# (GNU Octave + patched proto17/dji_droneid Octave scripts + turbofec/remove_turbo.exe).
#
# Usage (from any directory):
#   powershell -ExecutionPolicy Bypass -File D:\research\samples2djidroneid\windows\build_windows.ps1
#
# What it does:
#   1. clones/checks out pinned proto17/dji_droneid and ttsou/turbofec into <ResearchRoot>
#   2. applies windows\dji_droneid_windows.patch and windows\turbofec_mingw.patch
#   3. builds turbofec + cpp\remove_turbo.exe with w64devkit (gcc/g++, no autotools needed)
#   4. checks that octave-cli.exe is available and prints how to run the decoder
#
# The patches contain:
#   * process_file.patch from upstream samples2djidroneid (argv(), no plotting, etc.)
#   * Windows fixes: remove_turbo.exe suffix, temp file instead of /dev/shm/bits, quoting
#   * FFT-based normalized_xcorr_fast.m (same math, ~100x faster than the interpreter loop)
#   * MinGW fixes for turbofec: _aligned_malloc/_aligned_free, __always_inline for conv_sse.h
#   * turbofec is built with HAVE_SSE3/HAVE_SSE4_1/HAVE_AVX2 but WITHOUT PACK_LE
#     (the SSE decoder + big-endian bit packing is what remove_turbo/DJI payload CRC expects)

param(
    [string]$ResearchRoot = "",
    [string]$W64Bin = "",
    [string]$OctaveCli = "",
    [switch]$SkipBuild
)

# NOTE: PowerShell 5.1 turns native stderr (gcc warnings, git hints) into terminating
# errors when ErrorActionPreference is Stop, so keep it Continue and check $LASTEXITCODE
# explicitly below. `throw` still stops the script.
$ErrorActionPreference = "Continue"

if (-not $ResearchRoot) {
    $ResearchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
}
if (-not $W64Bin) { $W64Bin = Join-Path $ResearchRoot "tools\w64devkit\bin" }
if (-not $OctaveCli) {
    $OctaveCli = Join-Path $ResearchRoot "tools\octave-11.3.0-w64\octave-11.3.0-w64\mingw64\bin\octave-cli.exe"
}

$patchDir = $PSScriptRoot
$djiDir = Join-Path $ResearchRoot "dji_droneid"
$turboDir = Join-Path $ResearchRoot "turbofec"
$djiPatch = Join-Path $patchDir "dji_droneid_windows.patch"
$turboPatch = Join-Path $patchDir "turbofec_mingw.patch"
$normalizeLf = Join-Path $patchDir "normalize_lf.py"

$djiCommit = "7fa0fc4988f88c6f608e86c003e204171d892fa3"
$turboCommit = "6de1f4604933d6c21a0ff0c75401cffa7debf3cd"

function Require-Tool([string]$path, [string]$hint) {
    if (-not (Test-Path $path)) { throw "Missing $path. $hint" }
}

Require-Tool (Join-Path $W64Bin "gcc.exe") "Install/extract w64devkit there or pass -W64Bin."
Require-Tool (Join-Path $W64Bin "g++.exe") "Install/extract w64devkit there or pass -W64Bin."
Require-Tool (Join-Path $W64Bin "ar.exe") "Install/extract w64devkit there or pass -W64Bin."

$env:Path = "$W64Bin;$env:Path"

function Prepare-Repo {
    param([string]$Dir, [string]$Url, [string]$Commit, [string]$Patch, [string[]]$LfExts, [string]$Name)
    Write-Host "[$Name] preparing $Dir"
    if (-not (Test-Path (Join-Path $Dir ".git"))) {
        if (Test-Path $Dir) { Remove-Item -Recurse -Force $Dir }
        & git clone --quiet $Url $Dir
        if ($LASTEXITCODE -ne 0) { throw "[$Name] git clone failed" }
    }
    $head = (& git -C $Dir rev-parse HEAD).Trim()
    if ($head -ne $Commit) {
        Write-Host "[$Name] checking out $Commit (was $head)"
        & git -C $Dir fetch --quiet origin $Commit
        & git -C $Dir checkout --quiet --force $Commit
        if ($LASTEXITCODE -ne 0) { throw "[$Name] cannot checkout $Commit" }
    }
    # git apply --reverse --check succeeds if the patch is already in the tree
    & git -C $Dir apply --reverse --check $Patch 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[$Name] patch already applied"
        return
    }
    # convert CRLF -> LF for the touched source types so the LF patch applies cleanly
    & python $normalizeLf $Dir @LfExts | Out-Host
    & git -C $Dir apply --check $Patch 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "[$Name] patch does not apply cleanly; reset the repo to $Commit or delete it and rerun"
    }
    & git -C $Dir apply $Patch
    if ($LASTEXITCODE -ne 0) { throw "[$Name] git apply failed" }
    Write-Host "[$Name] patch applied"
}

Prepare-Repo -Dir $djiDir -Url "https://github.com/proto17/dji_droneid.git" -Commit $djiCommit -Patch $djiPatch -LfExts @(".m") -Name "dji_droneid"
Prepare-Repo -Dir $turboDir -Url "https://github.com/ttsou/turbofec.git" -Commit $turboCommit -Patch $turboPatch -LfExts @(".c", ".h") -Name "turbofec"

$crcPath = Join-Path $djiDir "cpp\CRC.h"
if (-not (Test-Path $crcPath)) {
    Write-Host "[dji_droneid] downloading CRC.h (CRCpp)"
    & curl.exe -sSL --retry 3 -o $crcPath "https://raw.githubusercontent.com/d-bahr/CRCpp/master/inc/CRC.h"
    if ($LASTEXITCODE -ne 0) { throw "cannot download CRC.h" }
}

if (-not $SkipBuild) {
    Write-Host "[turbofec] building static libturbofec.a (SSE3/SSE4.1/AVX2, no PACK_LE)"
    Push-Location $turboDir
    try {
        Get-ChildItem -Filter "*.o" -ErrorAction SilentlyContinue | Remove-Item -Force
        Remove-Item "libturbofec.a" -ErrorAction SilentlyContinue
        $cflags = @("-O2", "-march=native", "-DHAVE_SSE3", "-DHAVE_SSE4_1", "-DHAVE_AVX2", "-Iinclude")
        & gcc @cflags -c "src\conv_dec.c" "src\conv_enc.c" "src\conv_rate_match.c" "src\turbo_dec.c" "src\turbo_enc.c" "src\turbo_rate_match.c"
        if ($LASTEXITCODE -ne 0) { throw "turbofec compile failed" }
        & ar rcs "libturbofec.a" "conv_dec.o" "conv_enc.o" "conv_rate_match.o" "turbo_dec.o" "turbo_enc.o" "turbo_rate_match.o"
        if ($LASTEXITCODE -ne 0) { throw "turbofec ar failed" }
    } finally { Pop-Location }

    Write-Host "[dji_droneid] building cpp\remove_turbo.exe"
    Push-Location (Join-Path $djiDir "cpp")
    try {
        & g++ -O2 -Wall "remove_turbo.cc" -o "remove_turbo.exe" -I. -I..\..\turbofec\include -L..\..\turbofec -lturbofec -static 2>$null
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path "remove_turbo.exe")) { throw "remove_turbo build failed" }
        & ".\remove_turbo.exe" 2>$null | Out-Null  # usage text; exit code 1 is expected without args
    } finally { Pop-Location }
}

if (Test-Path $OctaveCli) {
    Write-Host "[octave] found $OctaveCli"
    & $OctaveCli --version | Select-Object -First 1
} else {
    Write-Warning "octave-cli.exe not found at $OctaveCli"
    Write-Host "Download https://ftp.gnu.org/gnu/octave/windows/octave-11.3.0-w64.zip (~815 MB),"
    Write-Host "extract into $ResearchRoot\tools\octave-11.3.0-w64 (expects octave-11.3.0-w64\mingw64\bin\octave-cli.exe),"
    Write-Host "or pass -OctaveCli <path> / set OCTAVE_CLI."
}

Write-Host ""
Write-Host "Build complete. Try:"
Write-Host "  python $(Join-Path $ResearchRoot 'samples2djidroneid\selftest_mini2.py')"
Write-Host "  python $(Join-Path $ResearchRoot 'samples2djidroneid\record_antsdr_cf32.py') --seconds 2"
Write-Host "  python $(Join-Path $ResearchRoot 'samples2djidroneid\samples2djidroneid_win.py') --samp-rate 30.72e6 <recording.cf32>"

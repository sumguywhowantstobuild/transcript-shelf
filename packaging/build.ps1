<#
.SYNOPSIS
Builds the Transcript Shelf installer from a clean environment and writes its SHA-256 next to it.

.DESCRIPTION
    1. a fresh virtual environment in build\venv (never the development .venv), with the three requirements files
       installed with hashes and wheels only, and the package installed from this folder
    2. the tests (unless -SkipTests: CI runs them in their own job)
    3. the program's icon file drawn into build\icon (app_icon.py), then PyInstaller: build\dist\TranscriptShelf holds
       TranscriptShelf.exe and tshelf.exe (both carrying that icon) and _internal\
    4. a smoke test: the built tshelf.exe checks a made-up note (proves the bundle starts and finds its data)
    5. the open-source licence texts (packaging\licences.py): every file of the bundle accounted for, licences\ and
       THIRD-PARTY-NOTICES.txt written into it, and the Qt libraries checked to be separate files that a replaced copy
       still starts with (in build\qtswap, made-up data only). Inno Setup is found first (not with -BundleOnly), because
       its licence text is one of them
    6. the installer's background pictures drawn, then the installer compiled into build\installer with its .sha256
       beside it (not with -BundleOnly); installer.iss itself refuses any Inno Setup but 7.1.x, and a bundle without the
       licence texts

Every step stops the script with an error when it fails. Output stays under build\ (git-ignored).

.PARAMETER Python
The Python 3.14 to make the environment from. Default: "py -3.14", else "python".

.PARAMETER IsccPath
ISCC.exe to use, when Inno Setup is not found from its install.

.PARAMETER SkipTests
Leave out the test run (CI has a job for it).

.PARAMETER BundleOnly
Stop after the PyInstaller build and its smoke test (no Inno Setup needed).

.PARAMETER NextVersion
Also compile the same bundle at the next patch version into build\installer-next, for the installer smoke check's
upgrade (packaging\installer_smoke.ps1). It is never uploaded or published.
#>
param(
    [string]$Python = '',
    [string]$IsccPath = '',
    [switch]$SkipTests,
    [switch]$BundleOnly,
    [switch]$NextVersion
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3.0

$Root = Split-Path -Parent $PSScriptRoot
$Build = Join-Path $Root 'build'
$Venv = Join-Path $Build 'venv'
$Work = Join-Path $Build 'work'
$Dist = Join-Path $Build 'dist'
$Installer = Join-Path $Build 'installer'
$Bundle = Join-Path $Dist 'TranscriptShelf'
$VenvPython = Join-Path $Venv 'Scripts\python.exe'

function Step([string]$Text) {
    Write-Host ''
    Write-Host "== $Text"
}

# Runs a program and stops the build when it exits with anything but 0.
function Run([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

# Runs a program and returns what it printed; stops the build when it exits with anything but 0.
function Capture([string]$Program, [string[]]$Arguments) {
    $output = & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
    return ($output -join "`n").Trim()
}

function Find-Python314 {
    $candidates = @()
    if ($Python) { $candidates += , @($Python) }
    else {
        if (Get-Command py -ErrorAction SilentlyContinue) { $candidates += , @('py', '-3.14') }
        $candidates += , @('python')
    }
    foreach ($candidate in $candidates) {
        try {
            $program = $candidate[0]
            $leading = @($candidate | Select-Object -Skip 1)
            # No quote marks inside the Python text: Windows PowerShell 5.1 strips them from a native program's arguments.
            $version = & $program @leading -c 'import sys; print(sys.version_info[0], sys.version_info[1])' 2>$null
            if ($LASTEXITCODE -eq 0 -and $version -eq '3 14') { return , $candidate }
        } catch { }
    }
    throw 'Python 3.14 was not found (pass -Python <path to python.exe>).'
}

function Find-Iscc {
    if ($IsccPath) {
        if (-not (Test-Path -LiteralPath $IsccPath)) { throw "ISCC.exe not found at $IsccPath" }
        return (Resolve-Path -LiteralPath $IsccPath).Path
    }
    $places = @()
    # Inno Setup records where it was installed, for the machine or for one user.
    foreach ($hive in 'HKLM:', 'HKCU:') {
        foreach ($view in 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall', 'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall') {
            Get-ChildItem -Path (Join-Path $hive $view) -ErrorAction SilentlyContinue |
                Where-Object { $_.PSChildName -like 'Inno Setup*_is1' } |
                ForEach-Object { $places += (Get-ItemProperty -Path $_.PSPath).InstallLocation }
        }
    }
    foreach ($base in ${env:ProgramFiles(x86)}, $env:ProgramFiles, (Join-Path $env:LOCALAPPDATA 'Programs')) {
        if ($base) { $places += (Join-Path $base 'Inno Setup 7') }
    }
    foreach ($place in $places) {
        if ($place) {
            $candidate = Join-Path $place 'ISCC.exe'
            if (Test-Path -LiteralPath $candidate) { return $candidate }
        }
    }
    throw 'ISCC.exe (Inno Setup 7.1) was not found: install Inno Setup, or pass -IsccPath.'
}


Set-Location $Root

Step 'Clean the build folders'
foreach ($folder in $Venv, $Work, $Dist, $Installer, (Join-Path $Build 'installer-next'), (Join-Path $Build 'smoke'), (Join-Path $Build 'qtswap')) {
    if (Test-Path -LiteralPath $folder) { Remove-Item -LiteralPath $folder -Recurse -Force }
}
New-Item -ItemType Directory -Path $Build -Force | Out-Null

Step 'Make a fresh virtual environment and install the pinned packages (hashes required, wheels only)'
$py = Find-Python314
$pyProgram = $py[0]
$pyLeading = @($py | Select-Object -Skip 1)
Run $pyProgram ($pyLeading + @('-m', 'venv', $Venv))
Run $VenvPython @('-m', 'pip', 'install', '--require-hashes', '--only-binary=:all:', '--no-cache-dir',
    '--disable-pip-version-check', '-r', 'requirements.txt', '-r', 'requirements-dev.txt', '-r', 'requirements-build.txt')
# The package itself, from this folder, with the setuptools the hashed file installed (nothing else is downloaded).
Run $VenvPython @('-m', 'pip', 'install', '--no-deps', '--no-build-isolation', '--no-cache-dir',
    '--disable-pip-version-check', '-e', '.')

if ($SkipTests) {
    Step 'Tests skipped (-SkipTests)'
} else {
    Step 'Run the tests'
    $env:QT_QPA_PLATFORM = 'offscreen'
    Run $VenvPython @('-m', 'pytest', '-q', '-n', 'auto', '-p', 'no:cacheprovider')
}

Step 'Read the version and the mutex name'
$Version = Capture $VenvPython @((Join-Path $PSScriptRoot 'version_info.py'), 'version')
$MutexName = Capture $VenvPython @((Join-Path $PSScriptRoot 'version_info.py'), 'mutex')
Write-Host "version $Version, mutex $MutexName"

Step 'Draw the program''s icon file (the app mark, 16 to 256 px)'
$Icon = Join-Path $Build 'icon\TranscriptShelf.ico'
if (Test-Path -LiteralPath $Icon) { Remove-Item -LiteralPath $Icon -Force }
$env:QT_QPA_PLATFORM = 'offscreen'
Run $VenvPython @((Join-Path $PSScriptRoot 'app_icon.py'), $Icon)

Step 'Build the bundle with PyInstaller'
Run $VenvPython @('-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', $Dist, '--workpath', $Work,
    (Join-Path $PSScriptRoot 'transcriber.spec'), '--', '--icon', $Icon)
foreach ($name in 'TranscriptShelf.exe', 'tshelf.exe', '_internal\transcript_shelf\engine_helper.py') {
    if (-not (Test-Path -LiteralPath (Join-Path $Bundle $name))) { throw "The bundle is missing $name" }
}

Step 'Smoke test: the built tshelf.exe checks a made-up note'
$Smoke = Join-Path $Build 'smoke'
$note = Capture $VenvPython @((Join-Path $PSScriptRoot 'smoke_note.py'), $Smoke, $Bundle)
Run (Join-Path $Bundle 'tshelf.exe') @('check', '--root', $Smoke, $note)

# Inno Setup is found before the licence texts are written, because its own licence text is one of them. A bundle-only
# build makes no installer, so it neither needs Inno Setup nor writes its text.
$Iscc = $null
if (-not $BundleOnly) {
    Step 'Find Inno Setup'
    $Iscc = Find-Iscc
    # Its version is checked by installer.iss itself (ISPP's Ver): the compile stops on anything but 7.1.x. The programs
    # carry no version resource and the banner prints none, so nothing outside the compiler can read it.
    Write-Host "Inno Setup at $Iscc (installer.iss refuses any version but 7.1.x)"
}

Step 'Account for every file of the bundle and write its open-source licence texts'
$Licences = Join-Path $PSScriptRoot 'licences.py'
$collectArguments = @($Licences, 'collect', $Bundle)
$verifyArguments = @($Licences, 'verify', $Bundle)
if ($Iscc) {
    $collectArguments += @('--inno', (Split-Path -Parent $Iscc))
    $verifyArguments += '--installer'
}
Run $VenvPython $collectArguments
Run $VenvPython $verifyArguments

Step 'Check that the Qt libraries stay separate files, and that a replaced one is the one loaded (made-up data, build\qtswap)'
Run $VenvPython @($Licences, 'qt-check', $Bundle, '--work', (Join-Path $Build 'qtswap'))

if ($BundleOnly) {
    Step "Bundle built (-BundleOnly): $Bundle"
    return
}

Step 'Draw the installer''s background pictures (light and dark, every display scaling)'
$Art = Join-Path $Build 'art'
if (Test-Path -LiteralPath $Art) { Remove-Item -LiteralPath $Art -Recurse -Force }
$env:QT_QPA_PLATFORM = 'offscreen'
Run $VenvPython @((Join-Path $PSScriptRoot 'installer_art.py'), $Art)

# One compile, called once per installer, so the next version can never differ from this one by more than its number.
function Compile-Installer([string]$AppVersion, [string]$OutputDir) {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
    # To the screen, not the pipeline: what ISCC prints must not become part of the path this returns.
    Run $Iscc @('/Qp', "/DAppVersion=$AppVersion", "/DAppMutexName=$MutexName", "/DBundleDir=$Bundle",
        "/DOutputDir=$OutputDir", "/DArtDir=$Art", "/DIconFile=$Icon", (Join-Path $PSScriptRoot 'installer.iss')) | Out-Host
    $written = Join-Path $OutputDir "TranscriptShelf-Setup-$AppVersion.exe"
    if (-not (Test-Path -LiteralPath $written)) { throw "The installer was not written: $written" }
    return $written
}

Step 'Compile the installer'
$Setup = Compile-Installer $Version $Installer

if ($NextVersion) {
    $parts = $Version.Split('.')
    $Next = '{0}.{1}.{2}' -f $parts[0], $parts[1], ([int]$parts[2] + 1)
    Step "Compile the same bundle as $Next (the upgrade the installer smoke check runs; never published)"
    $null = Compile-Installer $Next (Join-Path $Build 'installer-next')
}

Step 'Write the installer''s SHA-256'
$hash = (Get-FileHash -LiteralPath $Setup -Algorithm SHA256).Hash.ToLowerInvariant()
$sumFile = "$Setup.sha256"
[System.IO.File]::WriteAllText($sumFile, "$hash *$(Split-Path -Leaf $Setup)`n", (New-Object System.Text.UTF8Encoding($false)))
Write-Host "$hash  $Setup"
Write-Host "Done: $Setup"

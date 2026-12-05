#requires -Version 5.1
<#
.SYNOPSIS
Installs, upgrades and uninstalls the real Transcript Shelf installer on a clean GitHub-hosted Windows runner, and checks what it
did and did not touch.

.DESCRIPTION
  installer_smoke.ps1 -Installer <TranscriptShelf-Setup-N.exe> -Upgrade <TranscriptShelf-Setup-N+1.exe> -SmokeRoot <folder>
  installer_smoke.ps1 -SelfTest

1. Install N silently: both programs, one Installed apps entry at N, the PATH entry once, the Start menu shortcut, and the
   installed tshelf.exe checking the build's made-up note in -SmokeRoot (build.ps1's smoke folder).
2. Plant a made-up working folder (settings naming a made-up transcripts folder outside it, line, a run folder, a marked
   engine, marked captions; the inbox key under its real target, on the runner only) and a stray file in _internal.
3. Install N+1 over it: one entry at N+1, the PATH entry once, the stray file gone, the planted files unchanged.
4. Uninstall silently, waiting at most $UninstallSeconds for it to finish: a box nobody can see would hold it, and fails
   here. Then the program folder, entry, PATH entry, shortcut, working folder and key are gone, and the made-up
   transcripts folder is unchanged.

Every check prints PASS or FAIL. Exit 0 only when every check passed; 1 when one failed; 2 when the arguments were refused;
3 when this is not a clean GitHub-hosted runner, so nothing was done (the script installs a program and deletes the
tool's working folder and key: it must never run on a person's PC). Everything made up carries MU-.

-SelfTest checks the script's own comparisons on made-up folders under the temporary folder and stops: it installs
nothing and touches no registry. Each comparison is shown to pass on the same and to fail on a wrong result.
#>
[CmdletBinding()]
param(
    [string]$Installer = '',
    [string]$Upgrade = '',
    [string]$SmokeRoot = '',
    [switch]$SelfTest
)

Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'

$InstallSeconds = 300
$UninstallSeconds = 300
$AppId = '{77071219-F937-4B32-8466-11D08C3726E5}_is1'
$UninstallRoot = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall'
$KeyTarget = 'transcript-shelf/inbox-key'
$script:Passed = 0
$script:Failed = 0

function Report([string]$What, [bool]$Ok, [string]$Detail = '') {
    if ($Ok) { $script:Passed++; $word = 'PASS' } else { $script:Failed++; $word = 'FAIL' }
    if ($Detail) { Write-Host "$word  $What  ($Detail)" } else { Write-Host "$word  $What" }
}

# Every file under $Folder (hidden ones too) by its path inside it, with its SHA-256.
function Get-TreeHashes([string]$Folder) {
    $hashes = @{}
    $base = (Resolve-Path -LiteralPath $Folder).Path.TrimEnd('\') + '\'
    foreach ($file in Get-ChildItem -LiteralPath $Folder -File -Recurse -Force) {
        $hashes[$file.FullName.Substring($base.Length)] = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
    }
    return $hashes
}

# What differs between two Get-TreeHashes results, one line each; none when the trees are the same.
function Compare-Trees([hashtable]$Before, [hashtable]$After) {
    $differences = @()
    foreach ($name in $Before.Keys) {
        if (-not $After.ContainsKey($name)) { $differences += "missing: $name" }
        elseif ($After[$name] -ne $Before[$name]) { $differences += "changed: $name" }
    }
    foreach ($name in $After.Keys) {
        if (-not $Before.ContainsKey($name)) { $differences += "added: $name" }
    }
    return , $differences
}

# How many entries of a PATH value name $Entry (Windows compares them without case, and a trailing \ changes nothing).
function Get-PathCount([string]$PathValue, [string]$Entry) {
    $wanted = $Entry.TrimEnd('\')
    return @($PathValue -split ';' | Where-Object { $_.TrimEnd('\') -ieq $wanted }).Count
}

# Whether cmdkey's listing shows a stored credential for $Target. cmdkey names the target in its heading even when nothing
# is stored ("* NONE *"), so only an entry's own "Target:" line counts.
function Test-KeyListed([string]$Listing, [string]$Target) {
    return [regex]::IsMatch($Listing, '(?m)^\s*Target:.*\b' + [regex]::Escape($Target) + '\s*$')
}

# 'present' when the listing shows an entry for $Target, 'absent' only when cmdkey says plainly that nothing is stored
# ("* NONE *"), and 'unreadable' for anything else (an empty or odd listing is never taken for "absent").
function Get-KeyState([string]$Listing, [string]$Target) {
    if (Test-KeyListed $Listing $Target) { return 'present' }
    if ($Listing -match '\* NONE \*') { return 'absent' }
    return 'unreadable'
}

# True as soon as $Condition holds, false once $Seconds have passed without it.
function Wait-Until([scriptblock]$Condition, [int]$Seconds) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        if (& $Condition) { return $true }
        if ($clock.Elapsed.TotalSeconds -ge $Seconds) { return $false }
        Start-Sleep -Milliseconds 500
    }
}

function Invoke-SelfTest {
    $root = Join-Path ([IO.Path]::GetTempPath()) ("MU-smoke-selftest-" + [guid]::NewGuid().ToString('N'))
    try {
        $left = Join-Path $root 'left'
        New-Item -ItemType Directory -Path (Join-Path $left 'sub') -Force | Out-Null
        Set-Content -LiteralPath (Join-Path $left 'a.txt') -Value 'MU-a' -Encoding ascii
        Set-Content -LiteralPath (Join-Path $left 'sub\b.txt') -Value 'MU-b' -Encoding ascii
        $hidden = Join-Path $left '.hidden-marker'
        Set-Content -LiteralPath $hidden -Value 'MU-hidden' -Encoding ascii
        (Get-Item -LiteralPath $hidden -Force).Attributes = 'Hidden'
        $before = Get-TreeHashes $left
        $right = Join-Path $root 'right'
        Copy-Item -LiteralPath $left -Destination $right -Recurse -Force
        $same = Compare-Trees $before (Get-TreeHashes $right)
        Report 'same files compare as the same' ($same.Count -eq 0 -and $before.Count -eq 3) ($same -join '; ')
        Report 'a hidden file is compared too' ($before.ContainsKey('.hidden-marker'))

        Set-Content -LiteralPath (Join-Path $right 'sub\b.txt') -Value 'MU-b changed' -Encoding ascii
        $changed = Compare-Trees $before (Get-TreeHashes $right)
        Report 'a changed file is found' ($changed.Count -eq 1 -and $changed[0] -eq 'changed: sub\b.txt') ($changed -join '; ')

        Remove-Item -LiteralPath (Join-Path $right 'a.txt')
        Set-Content -LiteralPath (Join-Path $right 'sub\b.txt') -Value 'MU-b' -Encoding ascii
        $missing = Compare-Trees $before (Get-TreeHashes $right)
        Report 'a missing file is found' ($missing.Count -eq 1 -and $missing[0] -eq 'missing: a.txt') ($missing -join '; ')

        Set-Content -LiteralPath (Join-Path $right 'a.txt') -Value 'MU-a' -Encoding ascii
        Set-Content -LiteralPath (Join-Path $right 'MU-new.txt') -Value 'MU-new' -Encoding ascii
        $added = Compare-Trees $before (Get-TreeHashes $right)
        Report 'an added file is found' ($added.Count -eq 1 -and $added[0] -eq 'added: MU-new.txt') ($added -join '; ')

        $entry = 'C:\Users\MU-user\AppData\Local\Programs\Transcript Shelf'
        $twice = "C:\Windows;$entry\;c:\users\mu-user\appdata\local\programs\transcript shelf;C:\MU-other"
        Report 'the PATH entry counted without case and a trailing backslash' ((Get-PathCount $twice $entry) -eq 2)
        Report 'an absent PATH entry counts as none' ((Get-PathCount 'C:\Windows;C:\MU-other\Transcript Shelf2' $entry) -eq 0)

        $target = 'transcript-shelf/inbox-key'
        $none = "`r`nCurrently stored credentials for ${target}:`r`n`r`n* NONE *`r`n"
        $stored = "`r`nCurrently stored credentials for ${target}:`r`n`r`n    Target: LegacyGeneric:target=$target`r`n" +
            "    Type: Generic `r`n    User: MU-user`r`n    Local machine persistence`r`n"
        Report 'a listing that says NONE is no stored key' (-not (Test-KeyListed $none $target))
        Report 'a listing with the entry is a stored key' (Test-KeyListed $stored $target)
        Report 'another target''s entry is no stored key' (-not (Test-KeyListed ($stored -replace 'inbox-key', 'inbox-key-MU-other') $target))
        Report 'a stored key is "present" before the run, so the run refuses' ((Get-KeyState $stored $target) -eq 'present')
        Report 'a listing that says NONE is "absent"' ((Get-KeyState $none $target) -eq 'absent')
        Report 'an empty listing is "unreadable", never "absent"' ((Get-KeyState '' $target) -eq 'unreadable')
        Report 'an odd listing is "unreadable", never "absent"' ((Get-KeyState "ERROR: The parameter is incorrect.`r`n" $target) -eq 'unreadable')
        $never = 'MU-never-stored-' + [guid]::NewGuid().ToString('N')
        $listing = & cmdkey.exe "/list:$never" | Out-String  # reads only
        Report 'cmdkey''s own listing of a target never stored is no stored key' (-not (Test-KeyListed $listing $never)) $listing.Trim()

        $clock = [Diagnostics.Stopwatch]::StartNew()
        $gaveUp = -not (Wait-Until { $false } 1)
        $took = $clock.Elapsed.TotalSeconds
        Report 'the wait gives up at its limit' ($gaveUp -and $took -ge 1 -and $took -lt 10) ("{0:N1} s" -f $took)
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $met = Wait-Until { $true } 30
        Report 'the wait ends as soon as it is met' ($met -and $clock.Elapsed.TotalSeconds -lt 5)
    } finally {
        if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
    }
}

if ($SelfTest) {
    Invoke-SelfTest
    Write-Host "$($script:Passed) passed, $($script:Failed) failed"
    if ($script:Failed -gt 0) { exit 1 } else { exit 0 }
}

# ---- the real run: only on a clean GitHub-hosted runner -----------------------------------------------------------
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    Write-Host ('Refused: this script installs Transcript Shelf and deletes its working folder and key, so it runs only on a ' +
        'GitHub-hosted runner (GITHUB_ACTIONS true, RUNNER_ENVIRONMENT github-hosted). Nothing was done.')
    exit 3
}
$App = Join-Path $env:LOCALAPPDATA 'Programs\Transcript Shelf'
$Work = Join-Path $env:LOCALAPPDATA 'transcript-shelf'
$Entry = Join-Path $UninstallRoot $AppId
foreach ($there in $App, $Work, $Entry) {
    if (Test-Path -LiteralPath $there) {
        Write-Host "Refused: $there is already here, so this is not a clean machine. Nothing was done."
        exit 3
    }
}
# The made-up key is stored under the real target and the uninstall deletes it, so a key that is already there would be
# overwritten and lost: only a listing that plainly says nothing is stored lets the run start.
$listing = ''
try { $listing = & cmdkey.exe "/list:$KeyTarget" | Out-String; if ($LASTEXITCODE -ne 0) { $listing = '' } } catch { $listing = '' }
$keyState = Get-KeyState $listing $KeyTarget
if ($keyState -ne 'absent') {
    Write-Host "Refused: the stored key $KeyTarget is '$keyState' (a key is there, or the listing cannot be read), so this is not a clean machine. Nothing was done."
    exit 3
}
foreach ($pair in @(@('-Installer', $Installer), @('-Upgrade', $Upgrade))) {
    if (-not $pair[1] -or -not (Test-Path -LiteralPath $pair[1] -PathType Leaf)) {
        Write-Host "Refused: $($pair[0]) must name an installer file (got '$($pair[1])')."
        exit 2
    }
}
if (-not $SmokeRoot -or -not (Test-Path -LiteralPath $SmokeRoot -PathType Container)) {
    Write-Host "Refused: -SmokeRoot must name build.ps1's smoke folder (got '$SmokeRoot')."
    exit 2
}
function Get-SetupVersion([string]$File) {
    $match = [regex]::Match((Split-Path -Leaf $File), '^TranscriptShelf-Setup-(\d+\.\d+\.\d+)\.exe$')
    if (-not $match.Success) { return '' }
    return $match.Groups[1].Value
}
$Version = Get-SetupVersion $Installer
$NextVersion = Get-SetupVersion $Upgrade
if (-not $Version -or -not $NextVersion -or $Version -eq $NextVersion) {
    Write-Host "Refused: the two installers must be TranscriptShelf-Setup-<version>.exe at two versions (got '$Version' and '$NextVersion')."
    exit 2
}

function Get-UserPath { return [string](Get-ItemProperty -LiteralPath 'HKCU:\Environment' -Name Path -ErrorAction SilentlyContinue).Path }
$Shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'Transcript Shelf.lnk'

function Invoke-Setup([string]$File, [string]$Label) {
    Write-Host ''
    Write-Host "== Installing $Label"
    $log = Join-Path $env:RUNNER_TEMP "MU-setup-$Label.log"
    $process = Start-Process -FilePath $File -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', "/LOG=`"$log`"" -PassThru
    $null = $process.Handle  # so the exit code can still be read once it has ended
    $finished = $process.WaitForExit($InstallSeconds * 1000)
    if (-not $finished) {
        Report "$Label setup finished within $InstallSeconds s" $false
        try { $process.Kill() } catch { }
    } else {
        Report "$Label setup exited with 0" ($process.ExitCode -eq 0) "exit code $($process.ExitCode)"
    }
    if ((-not $finished -or $process.ExitCode -ne 0) -and (Test-Path -LiteralPath $log)) {
        Write-Host "-- setup's log ($log):"
        Get-Content -LiteralPath $log -Tail 40 | ForEach-Object { Write-Host "   $_" }
    }
}

function Test-Installed([string]$AtVersion) {
    foreach ($name in 'TranscriptShelf.exe', 'tshelf.exe') {
        Report "$name installed" (Test-Path -LiteralPath (Join-Path $App $name) -PathType Leaf)
    }
    $entries = @(Get-ChildItem -LiteralPath $UninstallRoot | Get-ItemProperty |
        Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like 'Transcript Shelf*' })
    Report 'one Installed apps entry' ($entries.Count -eq 1) "found $($entries.Count)"
    $shown = ''
    if (Test-Path -LiteralPath $Entry) { $shown = [string](Get-ItemProperty -LiteralPath $Entry).DisplayVersion }
    Report "the entry shows version $AtVersion" ($shown -eq $AtVersion) "shows '$shown'"
    $count = Get-PathCount (Get-UserPath) $App
    Report 'the PATH entry is there once' ($count -eq 1) "found $count"
    Report 'the Start menu shortcut is there' (Test-Path -LiteralPath $Shortcut)
    # The open-source licence texts travel with the program (packaging\licences.py writes them into the bundle): the notices
    # file, Inno Setup's own text (this installer is its program), and the folder of the rest.
    $licenceFiles = @(Get-ChildItem -LiteralPath (Join-Path $App 'licences') -Recurse -File -ErrorAction SilentlyContinue)
    $present = (Test-Path -LiteralPath (Join-Path $App 'THIRD-PARTY-NOTICES.txt') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $App 'licences\inno-setup\license.txt') -PathType Leaf) -and ($licenceFiles.Count -ge 20)
    Report 'the third-party notices are installed with their licence texts' $present "found $($licenceFiles.Count) licence files"
}

function New-MadeUpState([string]$Transcripts) {
    New-Item -ItemType Directory -Path (Join-Path $Transcripts 'youtube') -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $Transcripts 'youtube\MU-a-made-up-note.md') -Value '# MU- made-up note' -Encoding utf8
    # The run folder is named as the tool names its own (<link id>-<date>-<time>): the clean-up deletes in runs only by that
    # name, so a name with MU- in it would stay (the made-up part is what is inside it).
    foreach ($folder in 'runs\1-20261101-000000', 'engine\python', 'captions') {
        New-Item -ItemType Directory -Path (Join-Path $Work $folder) -Force | Out-Null
    }
    [IO.File]::WriteAllText((Join-Path $Work 'settings.env'), "TRANSCRIPTS_PATH=$Transcripts`n")
    Set-Content -LiteralPath (Join-Path $Work 'line.db') -Value 'MU-not-a-database' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $Work 'runs\1-20261101-000000\audio.mp3') -Value 'MU-not-audio' -Encoding ascii
    # The engine and captions carry the marker the engine setup and the captions store write (a plain file), so the
    # uninstall knows them as the tool's own.
    foreach ($marked in 'engine', 'captions') {
        Set-Content -LiteralPath (Join-Path $Work "$marked\.study-transcriber-owned") -Value 'MU-marker' -Encoding ascii
    }
    Set-Content -LiteralPath (Join-Path $Work 'engine\engine.json') -Value '{}' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $Work 'engine\python\python.exe') -Value 'MU-not-a-program' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $Work 'captions\1.srt') -Value 'MU-caption' -Encoding ascii
    $null = & cmdkey.exe "/generic:$KeyTarget" '/user:MU-user' '/pass:MU-not-a-real-key'
    Report 'the made-up key is stored' ($LASTEXITCODE -eq 0 -and (Test-Key))
}

function Test-Key { return (Test-KeyListed (& cmdkey.exe "/list:$KeyTarget" | Out-String) $KeyTarget) }

# The uninstaller (its copy in the temporary folder, _iu*), unins000.exe and the clean-up's TranscriptShelf.exe (the windowed
# program the uninstaller starts in view; 'tshelf' is the console command, which nothing here should leave running).
function Get-UninstallProcesses {
    return @(Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.ProcessName -like '_iu*' -or $_.ProcessName -like 'unins*' -or $_.ProcessName -eq 'TranscriptShelf' -or $_.ProcessName -eq 'tshelf' })
}

function Invoke-Uninstall {
    Write-Host ''
    Write-Host '== Uninstalling'
    $command = [string](Get-ItemProperty -LiteralPath $Entry).UninstallString
    $program = $command.Trim().Trim('"')
    Report 'the entry names its uninstaller' (Test-Path -LiteralPath $program -PathType Leaf) $program
    # Inno's uninstaller starts a copy of itself from the temporary folder and ends at once, so the wait is on what it
    # removes, with a limit: a box that is never answered (the clean-up's) would hold it until then. The clean-up is started
    # in view, never hidden, so a person would see and answer it (no box shows here: nothing is kept or running).
    $null = Start-Process -FilePath $program -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -PassThru
    $done = Wait-Until { -not (Test-Path -LiteralPath $Entry) -and -not (Test-Path -LiteralPath $App) -and
        @(Get-UninstallProcesses).Count -eq 0 } $UninstallSeconds
    $running = @(Get-UninstallProcesses)
    Report "the uninstall finished within $UninstallSeconds s" $done ("still running: " + (($running | ForEach-Object { $_.ProcessName }) -join ', '))
    $report = Join-Path $env:TEMP 'transcript-shelf-uninstall.txt'
    if (Test-Path -LiteralPath $report) {
        Write-Host '-- the clean-up''s report:'
        Get-Content -LiteralPath $report | ForEach-Object { Write-Host "   $_" }
    }
}

try {
    $Transcripts = Join-Path $env:RUNNER_TEMP 'MU-transcripts'
    Invoke-Setup $Installer $Version
    Test-Installed $Version
    # Listed from the resolved folder, so every note's full path starts with exactly $rootFull.
    $rootFull = (Resolve-Path -LiteralPath $SmokeRoot).Path.TrimEnd('\')
    $note = @(Get-ChildItem -LiteralPath $rootFull -Filter *.md -File -Recurse | Where-Object { $_.FullName -notmatch '\\\.git\\' })
    if ($note.Count -eq 1) {
        # `check` takes the note as <platform>/<name>.md inside --root, as build.ps1 passes it (a full path is refused).
        $relative = $note[0].FullName.Substring($rootFull.Length + 1).Replace('\', '/')
        # Windows PowerShell 5.1 turns a native program's stderr into errors under 'Stop': read it with 'Continue'.
        $ErrorActionPreference = 'Continue'
        $output = & (Join-Path $App 'tshelf.exe') check --root $rootFull $relative 2>&1 | Out-String
        $checked = $LASTEXITCODE
        $ErrorActionPreference = 'Stop'
        Report 'the installed tshelf.exe checks the made-up note' ($checked -eq 0) $output.Trim()
    } else {
        Report 'the smoke folder holds one made-up note' $false "found $($note.Count)"
    }

    # The uninstaller's clean-up is the windowed program's own route (TranscriptShelf.exe --cleanup). With a word after the flag
    # the clean-up refuses before it touches anything and ends with exit 1; if the route were missing the program would open
    # its window instead and the wait would run out. Nothing is cleaned up here.
    $route = Start-Process -FilePath (Join-Path $App 'TranscriptShelf.exe') -ArgumentList '--cleanup', 'MU-refused' -PassThru
    $null = $route.Handle  # so the exit code can still be read once it has ended
    $routed = $route.WaitForExit(60000)
    if (-not $routed) { try { $route.Kill() } catch { } }
    Report 'TranscriptShelf.exe --cleanup is the clean-up (a word after it is refused, exit 1)' ($routed -and $route.ExitCode -eq 1) $(if ($routed) { "exit code $($route.ExitCode)" } else { 'still running after 60 s' })

    New-MadeUpState $Transcripts
    $stray = Join-Path $App '_internal\MU-stale-from-the-old-build.txt'
    Set-Content -LiteralPath $stray -Value 'MU-stale' -Encoding ascii
    $plantedBefore = Get-TreeHashes $Work
    $notesBefore = Get-TreeHashes $Transcripts
    # Seven files planted in the working folder and one note: two empty snapshots would compare as "unchanged".
    Report 'the made-up state is planted' ($plantedBefore.Count -ge 7 -and $notesBefore.Count -eq 1) "$($plantedBefore.Count) files, $($notesBefore.Count) note"

    Invoke-Setup $Upgrade $NextVersion
    Test-Installed $NextVersion
    Report 'the upgrade cleared the old build''s stray file' (-not (Test-Path -LiteralPath $stray))
    $changed = Compare-Trees $plantedBefore (Get-TreeHashes $Work)
    Report 'the upgrade left the working folder as it was' ($changed.Count -eq 0) ($changed -join '; ')

    Invoke-Uninstall
    Report 'the program folder is gone' (-not (Test-Path -LiteralPath $App))
    Report 'the Installed apps entry is gone' (-not (Test-Path -LiteralPath $Entry))
    $count = Get-PathCount (Get-UserPath) $App
    Report 'the PATH entry is gone' ($count -eq 0) "found $count"
    Report 'the Start menu shortcut is gone' (-not (Test-Path -LiteralPath $Shortcut))
    $left = @()
    if (Test-Path -LiteralPath $Work) { $left = @(Get-ChildItem -LiteralPath $Work -Recurse -Force | ForEach-Object { $_.FullName }) }
    Report 'the working folder is gone' (-not (Test-Path -LiteralPath $Work)) ($left -join '; ')
    Report 'the key is gone' (-not (Test-Key))
    $notesChanged = Compare-Trees $notesBefore (Get-TreeHashes $Transcripts)
    Report 'the transcripts folder is untouched' ($notesChanged.Count -eq 0) ($notesChanged -join '; ')
} catch {
    Report 'the smoke check ran to the end' $false $_.Exception.Message
}

Write-Host ''
Write-Host "$($script:Passed) passed, $($script:Failed) failed"
if ($script:Failed -gt 0) { exit 1 } else { exit 0 }

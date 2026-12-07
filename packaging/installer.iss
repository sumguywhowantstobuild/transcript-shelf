; Inno Setup 7.1.x script for the per-user Transcript Shelf installer. Compile with packaging\build.ps1, which passes the four
; values below (nothing here is typed twice):
;   /DAppVersion=<_version.py>   /DAppMutexName=<APP_MUTEX in mutex.py>   /DBundleDir=<PyInstaller's TranscriptShelf folder>
;   /DOutputDir=<where the installer is written>
; The compiler's own version (ISPP's Ver): Inno Setup's programs carry an empty version resource and ISCC's banner
; prints none, so this is the one reliable place to check it.
#if Ver < EncodeVer(7, 1, 0) || Ver >= EncodeVer(7, 2, 0)
  #error This installer is compiled with Inno Setup 7.1.x only.
#endif
#ifndef AppVersion
  #error "AppVersion is not defined: compile with packaging\build.ps1 (it reads _version.py)."
#endif
#ifndef AppMutexName
  #error "AppMutexName is not defined: compile with packaging\build.ps1 (it reads APP_MUTEX from mutex.py)."
#endif
#ifndef BundleDir
  #error "BundleDir is not defined: compile with packaging\build.ps1."
#endif
#ifndef OutputDir
  #error "OutputDir is not defined: compile with packaging\build.ps1."
#endif
; The open-source licence texts travel with the program: build.ps1 writes THIRD-PARTY-NOTICES.txt and the licences folder into
; the bundle (packaging\licences.py) before compiling, and the whole bundle is copied below. The installer is never compiled
; without them, nor without Inno Setup's own licence text (this installer and its uninstaller are Inno Setup's programs).
#if !FileExists(BundleDir + "\THIRD-PARTY-NOTICES.txt")
  #error "THIRD-PARTY-NOTICES.txt is not in the bundle: compile with packaging\build.ps1 (it writes the licence texts)."
#endif
#if !FileExists(BundleDir + "\licences\inno-setup\license.txt")
  #error "Inno Setup's licence text is not in the bundle: compile with packaging\build.ps1 (it writes the licence texts)."
#endif

[Setup]
; A fixed id, never computed: a new installer with the same id replaces the old install in place (an upgrade). It is new
; with the rename (Task 0c): an installer of the old name is a different app to Windows, never upgraded in place.
AppId={{77071219-F937-4B32-8466-11D08C3726E5}
AppName=Transcript Shelf
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
; One person's own folder: no administrator prompt, no other user's account touched. The folder is fixed (the look block
; turns the folder page off and that must stay so) so the PATH entry and the uninstall always agree on it.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Transcript Shelf
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; The running window (app.py) and a running `tshelf run` (cli.py) hold this mutex (mutex.py); setup and uninstall
; refuse while it exists. Setup never closes the app itself.
AppMutex={#AppMutexName}
CloseApplications=no
; The install folder is added to the user's own PATH (see [Code]); other programs are told to read it again.
ChangesEnvironment=yes
UninstallDisplayName=Transcript Shelf
UninstallDisplayIcon={app}\TranscriptShelf.exe
OutputDir={#OutputDir}
OutputBaseFilename=TranscriptShelf-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes

; ==== LOOK: begin ===========================================================================================
; The installer's whole look is this one block: look C in light and dark, Ariel's pick 2026-11-27 (drawing
; designs/2026-11-27-installer-look/look-c.html). The wizard follows Windows' light or dark; one background picture per
; mode, drawn by packaging\installer_art.py at every size Inno lists, so Setup picks the one that fits the display
; scaling and nothing is stretched. The two side pictures are off, so the background is the only picture. Windows' own
; words and controls sit on it; high contrast drops the picture (Inno does that itself).
; Five pages, the usual Next, Next flow: Welcome, Shortcuts (the tasks page), Ready, Installing, Finished.
; DisableDirPage must stay yes (the install folder is fixed; the PATH entry and the uninstall rely on it).
#ifndef ArtDir
  #error "ArtDir is not defined: compile with packaging\build.ps1 (it draws the background pictures)."
#endif
; The installer's own program icon is the app mark, the same file both programs carry (app_icon.py).
#ifndef IconFile
  #error "IconFile is not defined: compile with packaging\build.ps1 (it draws the program's icon file)."
#endif
[Setup]
SetupIconFile={#IconFile}
WizardStyle=modern dynamic
WizardBackImageFile={#ArtDir}\back-light-*.png
WizardBackImageFileDynamicDark={#ArtDir}\back-dark-*.png
WizardBackColor=#F4F5F7
WizardBackColorDynamicDark=#121418
WizardImageFile=
WizardImageFileDynamicDark=
WizardSmallImageFile=
WizardSmallImageFileDynamicDark=
DisableWelcomePage=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=no
; The Ready page's summary: where it installs and the shortcut chosen.
AlwaysShowDirOnReadyPage=yes
DisableFinishedPage=no
; ==== LOOK: end =============================================================================================

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; An upgrade first clears the bundle's library folder (PyInstaller's one-folder layout), so a file the old build had and
; the new one dropped never stays behind to be loaded. The window is closed by then: setup refuses while it runs. The same for
; the licence texts, so the text of something the new build no longer holds does not stay behind as a promise.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licences"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Transcript Shelf"; Filename: "{app}\TranscriptShelf.exe"
Name: "{autodesktop}\Transcript Shelf"; Filename: "{app}\TranscriptShelf.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\TranscriptShelf.exe"; Description: "{cm:LaunchProgram,Transcript Shelf}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; First of the uninstall: the program deletes its own key, settings, line and engine by name (half A, uninstall.py), and
; shows a box naming anything it kept, or a Retry/Cancel box while the window or a command still runs. Inno then removes
; the program files. It runs from the windowed program, started in view (never `runhidden`, and no other hide flag): Windows
; applies a program's start flag to the first window it shows, so a hidden start would hide those boxes, and the
; uninstaller (which waits for it) would wait for a box nobody can see. The console program deletes nothing.
Filename: "{app}\TranscriptShelf.exe"; Parameters: "--cleanup"; Flags: waituntilterminated; RunOnceId: "TranscriptShelfCleanup"

[Code]
const
  EnvironmentKey = 'Environment';
  PathValue = 'Path';

// A Path entry as it is compared: spaces and a closing backslash dropped, capitals ignored.
function NormalEntry(Entry: String): String;
begin
  Result := Lowercase(RemoveBackslashUnlessRoot(Trim(Entry)));
end;

// The Path with the entries that are Dir taken out. Every other entry stays exactly as written, in its order (empty
// ones too), so a Path without Dir comes back unchanged.
function PathWithout(Path, Dir: String): String;
var
  Rest, Entry, Wanted: String;
  Where: Integer;
  Kept, Done: Boolean;
begin
  Wanted := NormalEntry(Dir);
  Result := '';
  Kept := False;
  Done := False;
  Rest := Path;
  repeat
    Where := Pos(';', Rest);
    if Where = 0 then
    begin
      Entry := Rest;
      Done := True;
    end
    else
    begin
      Entry := Copy(Rest, 1, Where - 1);
      Rest := Copy(Rest, Where + 1, Length(Rest));
    end;
    if NormalEntry(Entry) <> Wanted then
    begin
      if Kept then
        Result := Result + ';';
      Result := Result + Entry;
      Kept := True;
    end;
  until Done;
end;

// Adds the install folder to the user's own Path once: an upgrade finds it there and leaves the Path alone.
procedure AddToPath(Dir: String);
var
  Path: String;
begin
  if not RegQueryStringValue(HKCU, EnvironmentKey, PathValue, Path) then
    Path := '';
  if PathWithout(Path, Dir) <> Path then
    Exit;
  if (Path <> '') and (Path[Length(Path)] <> ';') then
    Path := Path + ';';
  RegWriteExpandStringValue(HKCU, EnvironmentKey, PathValue, Path + Dir);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    AddToPath(ExpandConstant('{app}'));
end;

// After the files are gone: only the entry that is the install folder leaves the Path.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Path, Without: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if RegQueryStringValue(HKCU, EnvironmentKey, PathValue, Path) then
    begin
      Without := PathWithout(Path, ExpandConstant('{app}'));
      if Without <> Path then
        RegWriteExpandStringValue(HKCU, EnvironmentKey, PathValue, Without);
    end;
  end;
end;

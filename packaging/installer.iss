; Inno Setup script: wraps dist\DeckManager in a single download.
; Run by build.ps1, which assembles that folder first.
; Output: dist\DeckManager-Setup.exe

#ifndef AppVersion
  #error Pass the version, e.g. ISCC /DAppVersion=1.2.3 installer.iss
#endif

[Setup]
; Every path below is relative to the project folder, not this one.
SourceDir=..
; Identifies the app across versions so updates replace it. Never change this.
AppId={{6E0B7C1D-3F52-4C0B-9A57-D2B1F8A4E963}
AppName=Deck Manager
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoDescription=Deck Manager installer
VersionInfoProductName=Deck Manager
AppPublisher=Ben-Bobo
AppPublisherURL=https://github.com/Ben-Bobo/mtg-deck-manager
; Per-user, so no admin prompt. {autopf} is then %LOCALAPPDATA%\Programs. The
; collection lives in %LOCALAPPDATA%\DeckManager: keep the two apart, so that
; updating and uninstalling never touch it.
PrivilegesRequired=lowest
DefaultDirName={autopf}\DeckManager
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=deckmanager\static\icons\icon.ico
UninstallDisplayIcon={app}\app\static\icon.ico
; The app has no window of its own to close, so an update has to end it.
CloseApplications=force
RestartApplications=no
OutputDir=dist
OutputBaseFilename=DeckManager-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Clear the previous version so stale files don't linger.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\lib"
Type: filesandordirs; Name: "{app}\python"
; Up to v1.7.1 the app was a PyInstaller build with this layout.
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\DeckManager.exe"

[Files]
Source: "dist\DeckManager\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Deck Manager"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\main.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\static\icon.ico"
Name: "{autodesktop}\Deck Manager"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\main.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\static\icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\main.py"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,Deck Manager}"; Flags: nowait postinstall skipifsilent

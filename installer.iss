; Inno Setup script: wraps the one-dir PyInstaller build in a single download.
; Build DeckManager.spec first, then:
;   ISCC /DAppVersion=1.2.3 installer.iss
; Output: dist\DeckManager-Setup.exe

#ifndef AppVersion
  #error Pass the version, e.g. ISCC /DAppVersion=1.2.3 installer.iss
#endif

[Setup]
; Identifies the app across versions so updates replace it. Never change this.
AppId={{6E0B7C1D-3F52-4C0B-9A57-D2B1F8A4E963}
AppName=Deck Manager
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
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
SetupIconFile=static\icon.ico
UninstallDisplayIcon={app}\DeckManager.exe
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
; Clear the previous version's libraries so stale ones don't linger.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\DeckManager\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Deck Manager"; Filename: "{app}\DeckManager.exe"
Name: "{autodesktop}\Deck Manager"; Filename: "{app}\DeckManager.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DeckManager.exe"; Description: "{cm:LaunchProgram,Deck Manager}"; Flags: nowait postinstall skipifsilent

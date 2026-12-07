; Inno Setup script - crea TapoDesktop-Setup-<versione>.exe
; Compilato automaticamente da GitHub Actions (.github/workflows/release.yml)

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "Tapo Desktop"
#define MyAppExe "TapoViewer.exe"

[Setup]
AppId={{8C1F3E2A-5B7D-4E8A-9F21-3D6C7B0A9E54}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Pietro Ibba
AppPublisherURL=https://github.com/Pietroibba/tapo-desktop
AppSupportURL=https://github.com/Pietroibba/tapo-desktop/issues
DefaultDirName={autopf}\TapoDesktop
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; installazione per l'utente corrente: non servono permessi di amministratore
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=installer
OutputBaseFilename=TapoDesktop-Setup-{#MyAppVersion}
SetupIconFile=tapo_viewer.ico
UninstallDisplayIcon={app}\{#MyAppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\TapoViewer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

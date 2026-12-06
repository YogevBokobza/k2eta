; k2eta installer (Inno Setup 6). Built by packaging\build.ps1, which passes AppVersion.
; Per-user install: no admin rights, no UAC prompt. Uninstalling keeps the data folder
; (%LOCALAPPDATA%\k2eta: the logs of your prints and your calibration).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F1B7C1E-2D5A-4C59-9E0B-7A3D2E8B4F10}
AppName=k2eta
AppVersion={#AppVersion}
AppVerName=k2eta {#AppVersion}
AppPublisher=k2eta
AppPublisherURL=https://github.com/YogevBokobza/k2eta
AppSupportURL=https://github.com/YogevBokobza/k2eta/issues
DefaultDirName={localappdata}\Programs\k2eta
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=k2eta-setup-{#AppVersion}
SetupIconFile=..\build\k2eta.ico
UninstallDisplayIcon={app}\k2eta.exe
UninstallDisplayName=k2eta
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=force
RestartApplications=no
LicenseFile=..\LICENSE

[Tasks]
Name: autostart; Description: "Start k2eta with Windows (recommended: it records every print)"

[Files]
Source: "..\dist\k2eta\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[InstallDelete]
; files of an older version that a newer one no longer ships
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{userprograms}\k2eta"; Filename: "{app}\k2eta.exe"; Comment: "Print-time prediction for the Creality K2"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "k2eta"; \
  ValueData: """{app}\k2eta.exe"" --background"; Tasks: autostart

[Run]
Filename: "{app}\k2eta.exe"; Description: "Open k2eta now"; Flags: nowait postinstall

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im k2eta.exe"; Flags: runhidden; RunOnceId: "StopK2eta"
; the tray menu can set this value too, so remove it whether or not the installer did
Filename: "{sys}\reg.exe"; Parameters: "delete HKCU\Software\Microsoft\Windows\CurrentVersion\Run /v k2eta /f"; Flags: runhidden; RunOnceId: "NoAutostart"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  { an upgrade replaces the files of a running k2eta: stop it first }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /im k2eta.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;

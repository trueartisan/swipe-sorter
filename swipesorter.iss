#define MyAppName "Swipe Sorter"
#define MyAppVersion "1.0.1"
#define MyAppExeName "SwipeSorter.exe"

[Setup]
AppId={{B6B2E9B4-6F1A-4E39-9C9B-5F6C2E8C9B21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=trueartisan
AppPublisherURL=https://github.com/trueartisan
AppCopyright=Copyright (c) 2026 trueartisan
VersionInfoCompany=trueartisan
LicenseFile=LICENSE.txt
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
OutputBaseFilename=SwipeSorter-Setup-v{#MyAppVersion}
VersionInfoVersion=1.0.1.0
VersionInfoProductName={#MyAppName}
SetupIconFile=static\icon.ico
OutputDir=dist_installer
Compression=lzma
SolidCompression=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "models\model.onnx"; DestDir: "{app}\models"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]

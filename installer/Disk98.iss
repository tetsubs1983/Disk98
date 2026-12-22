; Disk98 インストーラー (Inno Setup 6)
; ビルド: ..\build.ps1 (PyInstaller で dist\Disk98 を作ってから ISCC でコンパイル)

#define AppName "Disk98"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppExe "Disk98.exe"

[Setup]
AppId={{A4D1C6F2-58B7-4E0C-8F39-1D98E7B2640A}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
AppComments=PC-98 ディスクファイラー
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\..
OutputBaseFilename={#AppName}_Setup_{#AppVersion}
SetupIconFile=..\assets\Disk98.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName} (PC-98 ディスクファイラー)
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ChangesAssociations=yes
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} セットアップ

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "デスクトップにショートカットを作る"; GroupDescription: "ショートカット:"; Flags: unchecked

[Files]
Source: "..\dist\Disk98\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; スタートメニューのショートカット名が Windows 検索の対象。「98」「ディスク」どちらでも見つかる
Name: "{autoprograms}\Disk98 PC-98 ディスクファイラー"; Filename: "{app}\{#AppExe}"; Comment: "PC-98 仮想ディスクの読み書き"; AppUserModelID: "Disk98.App"
Name: "{autodesktop}\Disk98 PC-98 ディスクファイラー"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "Disk98.App"

[Registry]
; App Paths: 「ファイル名を指定して実行」(Win+R) や検索で disk98 と打つだけで起動できるようにする
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\{#AppExe}"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExe}"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\{#AppExe}"; ValueType: string; ValueName: "Path"; ValueData: "{app}"

; 「プログラムから開く」の候補に出す (既定の関連付けは変えない)
Root: HKA; Subkey: "Software\Classes\Disk98.Image"; ValueType: string; ValueName: ""; ValueData: "PC-98 ディスクイメージ"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\Disk98.Image\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExe},0"
Root: HKA; Subkey: "Software\Classes\Disk98.Image\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""
Root: HKA; Subkey: "Software\Classes\.d88\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.88d\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.d98\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.98d\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.fdi\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.nfd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.fdd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.dcp\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.dcu\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.dim\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.hdm\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.xdf\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.tfd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.2hd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.hdi\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.nhd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.thd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.hdd\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.slh\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.hds\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.hdn\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\.hda\OpenWithProgids"; ValueType: string; ValueName: "Disk98.Image"; ValueData: ""; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExe}"; Description: "Disk98 を起動する"; Flags: nowait postinstall skipifsilent

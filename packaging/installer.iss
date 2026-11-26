; 硬字幕工坊 v1.0.0 安装包（Inno Setup 6）
; 编译：packaging\build_installer.ps1  或  ISCC.exe packaging\installer.iss
;
; 约定：
;   * 程序装到 {autopf}\hardsub-studio（Program Files，需要管理员）；
;   * **用户数据不落在安装目录**：runs/ 与 logs/ 由程序写到 %LOCALAPPDATA%\hardsub-studio；
;   * 卸载时清理安装目录遗留的 runs/logs，但**绝不删除** %LOCALAPPDATA% 下的用户数据。

#define AppName "硬字幕工坊"
#define AppVersion "1.0.0"
#define AppExe "hardsub-studio.exe"

[Setup]
AppId={{B2C9E6A1-7A44-4C1B-9E3D-8F0A5C7D61E2}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=hardsub-studio
DefaultDirName={autopf}\hardsub-studio
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=output
OutputBaseFilename=hardsub-studio-setup-v{#AppVersion}
SetupIconFile=logo.ico
InfoAfterFile=after_install.txt
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 默认装到 Program Files（需要 UAC）；/CURRENTUSER 时退化为 %LOCALAPPDATA%\Programs，便于静默安装
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
; 安装包本身约 400 MB（lzma2 压完），留足解压空间
ExtraDiskSpaceRequired=0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
Source: "..\dist\hardsub-studio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "立即运行 {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清安装目录里可能残留的运行产物；用户数据在 %LOCALAPPDATA%，不在此列
Type: filesandordirs; Name: "{app}\runs"
Type: filesandordirs; Name: "{app}\logs"

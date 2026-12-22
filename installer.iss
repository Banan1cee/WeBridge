#ifndef StageRoot
  #define StageRoot "stage"
#endif

[Setup]
AppId={{6FC1C8AC-DD8B-445D-8F32-F75F11A322B0}
AppName=WeBridge
AppVersion=1.3.5
VersionInfoVersion=1.3.5.0
AppPublisher=whalegirl12
DefaultDirName={localappdata}\Programs\WeBridge
UsePreviousAppDir=yes
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=yes
SetupIconFile=WeBridge.ico
UninstallDisplayIcon={app}\WeBridge.exe
OutputBaseFilename=WeBridge-1.3.5-Setup-x64
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"

[Files]
Source: "{#StageRoot}\*"; DestDir: "{app}"; Excludes: "\data,\state,wechatauto_db,wechatauto_keys,wechatauto_logs,keys.json,*.db,*.db-*,*.sqlite3,*.sqlite3-*,*.log,*\__pycache__\*,*.pyc"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
Type: files; Name: "{app}\Webrige.exe"
Type: files; Name: "{app}\Webrige.ico"
Type: files; Name: "{app}\webrige.py"
Type: files; Name: "{app}\voice\WebrigeVoice.exe"
Type: files; Name: "{app}\voice\WebrigeVoice.dll"
Type: files; Name: "{app}\voice\WebrigeVoice.deps.json"
Type: files; Name: "{app}\voice\WebrigeVoice.runtimeconfig.json"
Type: files; Name: "{autoprograms}\Webrige.lnk"
Type: files; Name: "{autodesktop}\Webrige.lnk"
Type: files; Name: "{app}\bridge\visual_reply.py"
Type: files; Name: "{app}\qwen_client.py"
Type: filesandordirs; Name: "{app}\python\Lib\site-packages\wechatauto"
Type: filesandordirs; Name: "{app}\python\Lib\site-packages\wechatauto_replica-1.2.9.dist-info"
Type: filesandordirs; Name: "{app}\python\Lib\site-packages\wechatauto_replica-1.2.20.dist-info"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; Flags: unchecked

[Icons]
Name: "{autoprograms}\WeBridge"; Filename: "{app}\WeBridge.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\WeBridge"; Filename: "{app}\WeBridge.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\WeBridge.exe"; Description: "打开 WeBridge"; Flags: nowait postinstall skipifsilent

[Code]
procedure RegisterExtraCloseApplicationsResources;
var
  PreviousExecutable: String;
begin
  PreviousExecutable := ExpandConstant('{app}\Webrige.exe');
  if FileExists(PreviousExecutable) then
    RegisterExtraCloseApplicationsResource(PreviousExecutable);
end;

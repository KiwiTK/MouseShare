#define AppName "MouseShare"
#define AppVersion "0.8.51"
#define SourceDir "..\dist\MouseShare"

[Setup]
AppId={{57978AB7-DA5B-46D8-BB3F-69D818F7EC10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Kiwi
AppPublisherURL=https://github.com/KiwiTK/MouseShare
DefaultDirName={autopf}\MouseShare
DefaultGroupName=MouseShare
UninstallDisplayIcon={app}\MouseShare.exe
OutputDir=..\dist
OutputBaseFilename=MouseShare-{#AppVersion}-Windows-x64-Setup
SetupIconFile=..\build\icons\MouseShare.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
ShowLanguageDialog=no
CloseApplications=yes
RestartApplications=no
; The wizard's first page shows a Simplified Chinese MIT translation. The isl
; language pack only covers wizard chrome, never the LicenseFile body, so a
; Chinese text file (UTF-8 BOM, CRLF) is required to avoid an English page or
; mojibake on a non-Chinese Windows codepage.
LicenseFile=LICENSE-zh.txt
InfoAfterFile=..\docs\INSTALL-Windows.txt
Uninstallable=yes

[Languages]
; ChineseSimplified.isl is checked in because the CI runner's Inno Setup 6
; is not guaranteed to ship the Simplified Chinese language pack. Layering it
; over the compiler's own Default.isl keeps every required message present even
; if the checked-in translation targets a slightly newer Inno Setup version.
; A single language entry plus ShowLanguageDialog=no means no language picker.
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\docs\INSTALL-Windows.txt"; DestDir: "{app}"; DestName: "INSTALL.txt"
; Keep the English original installed: the Chinese page is a reading aid only.
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{group}\MouseShare"; Filename: "{app}\MouseShare.exe"; IconFilename: "{app}\MouseShare-{#AppVersion}.ico"; IconIndex: 0
; An existing desktop shortcut is never touched by a Task-bound [Icons] entry
; when the task is unchecked on an upgrade, so old builds kept showing the
; padded macOS-style icon forever. Recreate it whenever one already exists.
Name: "{commondesktop}\MouseShare"; Filename: "{app}\MouseShare.exe"; IconFilename: "{app}\MouseShare-{#AppVersion}.ico"; IconIndex: 0; Check: ShouldCreateDesktopIcon
Name: "{group}\卸载 MouseShare"; Filename: "{uninstallexe}"

[Run]
; Former tasks 2 (firewall) and 3 (lock-screen service) are now enabled by
; default on every machine: no Tasks: binding means these always run. The
; [UninstallRun] section below already removes both without any condition.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""MouseShare LAN TCP"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""MouseShare LAN UDP"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""MouseShare LAN TCP"" dir=in action=allow program=""{app}\MouseShare.exe"" protocol=TCP localport=24872 profile=private remoteip=localsubnet"; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""MouseShare LAN UDP"" dir=in action=allow program=""{app}\MouseShare.exe"" protocol=UDP localport=24871 profile=private remoteip=localsubnet"; Flags: runhidden
Filename: "{app}\MouseShareService.exe"; Parameters: "--install"; Flags: runhidden
Filename: "{app}\MouseShare.exe"; Description: "启动 MouseShare"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM MouseShare.exe"; Flags: runhidden
Filename: "{app}\MouseShareService.exe"; Parameters: "--uninstall"; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""MouseShare LAN TCP"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""MouseShare LAN UDP"""; Flags: runhidden

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "MouseShare"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\MouseSharePaste"; Flags: dontcreatekey uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Directory\shell\MouseSharePaste"; Flags: dontcreatekey uninsdeletekey

[Code]
procedure SHChangeNotify(wEventId: Longint; uFlags: Longint; dwItem1: Longint; dwItem2: Longint);
  external 'SHChangeNotify@shell32.dll stdcall';

function ShouldCreateDesktopIcon: Boolean;
begin
  Result := WizardIsTaskSelected('desktopicon') or
            FileExists(ExpandConstant('{commondesktop}\MouseShare.lnk')) or
            FileExists(ExpandConstant('{userdesktop}\MouseShare.lnk'));
end;

// Windows caches shortcut icons by (exe, icon path, index). A freshly written
// MouseShare.ico under the same path is NOT enough: the shell keeps serving the
// old cached artwork forever on some machines (one fresh install shows the new
// icon, an upgraded machine keeps the small padded one). [Icons] therefore
// points at a versioned .ico so every upgrade is a cache miss. Also drop a
// shortcut left on the user's own desktop and ask the shell to flush.
procedure CurStepChanged(CurStep: TSetupStep);
var
  UserShortcut, IconCache: String;
begin
  if CurStep = ssInstall then
  begin
    IconCache := ExpandConstant('{localappdata}\IconCache.db');
    if FileExists(IconCache) then
      DeleteFile(IconCache);  // best effort; Explorer may still hold it open
  end;
  if CurStep <> ssPostInstall then
    Exit;
  UserShortcut := ExpandConstant('{userdesktop}\MouseShare.lnk');
  if FileExists(UserShortcut) then
    DeleteFile(UserShortcut);
  SHChangeNotify($08000000, $0000, 0, 0);  // SHCNE_ASSOCCHANGED, SHCNF_IDLIST
  SHChangeNotify($00001000, $0000, 0, 0);  // SHCNE_UPDATEDIR, force a repaint
end;

// Stop running instances before replacing files, so upgrading never hits
// "DeleteFile failed; code 5" while the old build is still running.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM MouseShare.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM MouseShareService.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop MouseShareInputService', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
end;


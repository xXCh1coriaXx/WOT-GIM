; Inno Setup 6 script for WOT G.I.M. Built by installer/build_installer.py, which passes
; AppVersion, StageDir, OutputDir and OutputBase with /D, and Lite for the edition without the
; garage and texture upscaling. Lite has its own AppId and program folder, so both editions can be
; installed side by side. They share the data folder, and so the graphics settings; Lite leaves the
; full app's own settings and files in it alone. They write the same mod files into the game: the
; last "Apply to game" wins, and uninstalling either one puts the original game files back.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef StageDir
  #error StageDir is required (use installer/build_installer.py)
#endif
#ifndef OutputDir
  #define OutputDir "..\dist\installer"
#endif
#ifndef OutputBase
  #define OutputBase "WOT-GIM-Setup-" + AppVersion
#endif

; The AppIds never change: Windows uses them to find an earlier version to update.
#ifdef Lite
  #define AppName "WOT G.I.M Lite"
  #define AppUserModelID "WOT.GIM.Lite.Desktop"
  #define AppGuid "{B2E4C1D9-7A06-4F38-8C5D-91E3A60F2D74}"
  #define OtherAppGuid "{6F0B8C7A-3D52-4E1B-9A47-5C2E8D1F7B93}"
#else
  #define AppName "WOT G.I.M"
  #define AppUserModelID "WOT.GIM.Desktop"
  #define AppGuid "{6F0B8C7A-3D52-4E1B-9A47-5C2E8D1F7B93}"
  #define OtherAppGuid "{B2E4C1D9-7A06-4F38-8C5D-91E3A60F2D74}"
#endif

[Setup]
AppId={{#AppGuid}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#FileVersion}
VersionInfoProductTextVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; Setup never asks for administrator rights, which is what this guard protects. With it on, the
; uninstaller can't restore a game that was moved to another drive with a folder link (junction).
RedirectionGuard=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#StageDir}\unified\gui_static\favicon.ico
UninstallDisplayIcon={app}\unified\gui_static\favicon.ico
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBase}
UsePreviousAppDir=yes
DirExistsWarning=yes
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; Left behind by 0.8.0, which offered the WoT Perf companion app.
Type: filesandordirs; Name: "{app}\wot-perf"
Type: files; Name: "{app}\shadows\dist\proxy\d3d11.pdb"
; Clear stale bytecode when upgrading over 1.0.x / 1.1.0.
Type: filesandordirs; Name: "{app}\unified\__pycache__"
Type: filesandordirs; Name: "{app}\unified\core\__pycache__"
Type: filesandordirs; Name: "{app}\unified\web\__pycache__"
Type: filesandordirs; Name: "{app}\unified\web\routes\__pycache__"
Type: filesandordirs; Name: "{app}\unified\garage_sync\__pycache__"
Type: filesandordirs; Name: "{app}\unified\inspector\__pycache__"
Type: filesandordirs; Name: "{app}\unified\replay_lab\__pycache__"
Type: filesandordirs; Name: "{app}\unified\replay_lab\studio\__pycache__"
Type: filesandordirs; Name: "{app}\textures\__pycache__"
Type: filesandordirs; Name: "{app}\textures\scripts\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\proxy\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\cpu_opt\__pycache__"
Type: filesandordirs; Name: "{app}\frame_inspector\__pycache__"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\wot-gim.exe"; \
  Parameters: "--tray"; WorkingDir: "{app}"; \
  IconFilename: "{app}\unified\gui_static\favicon.ico"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\wot-gim.exe"; \
  Parameters: "--tray"; WorkingDir: "{app}"; \
  IconFilename: "{app}\unified\gui_static\favicon.ico"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\wot-gim.exe"; Parameters: "--tray"; \
  WorkingDir: "{app}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Runtime-added files (pip-installed DirectML, downloaded tools, deployed proxy build, ...).
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\tools"
Type: filesandordirs; Name: "{app}\wot-gim.exe.WebView2"
Type: filesandordirs; Name: "{app}\shadows\dist"
Type: files; Name: "{app}\install.json"
Type: filesandordirs; Name: "{app}\unified\__pycache__"
Type: filesandordirs; Name: "{app}\unified\core\__pycache__"
Type: filesandordirs; Name: "{app}\unified\web\__pycache__"
Type: filesandordirs; Name: "{app}\unified\web\routes\__pycache__"
Type: filesandordirs; Name: "{app}\unified\garage_sync\__pycache__"
Type: filesandordirs; Name: "{app}\unified\inspector\__pycache__"
Type: filesandordirs; Name: "{app}\unified\replay_lab\__pycache__"
Type: filesandordirs; Name: "{app}\unified\replay_lab\studio\__pycache__"
Type: filesandordirs; Name: "{app}\textures\__pycache__"
Type: filesandordirs; Name: "{app}\textures\scripts\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\proxy\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\cpu_opt\__pycache__"
Type: filesandordirs; Name: "{app}\frame_inspector\__pycache__"

[Code]
const
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';
  VCRedistUrl = 'https://aka.ms/vs/17/release/vc_redist.x64.exe';
  WebView2Guid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
#ifndef Lite
  MinFreeGB = 20;
#endif

var
  DataPage: TInputDirWizardPage;
  DownloadPage: TDownloadWizardPage;
  NeedWebView2, NeedVCRedist: Boolean;

{ ---------- helpers shared by installer and uninstaller ---------- }

function ReadJsonString(const FileName, Key: String): String;
var
  Lines: TArrayOfString;
  S: String;
  P, I, L: Integer;
  Ch: Char;
begin
  Result := '';
  if not LoadStringsFromFile(FileName, Lines) then Exit;
  S := '';
  for L := 0 to GetArrayLength(Lines) - 1 do
    S := S + Lines[L];
  P := Pos('"' + Key + '"', S);
  if P = 0 then Exit;
  I := P + Length(Key) + 2;
  while (I <= Length(S)) and (S[I] <> '"') do I := I + 1;  { opening quote of the value }
  I := I + 1;
  while I <= Length(S) do
  begin
    Ch := S[I];
    if Ch = '\' then
    begin
      I := I + 1;
      if I <= Length(S) then Result := Result + S[I];
    end
    else if Ch = '"' then
      Break
    else
      Result := Result + Ch;
    I := I + 1;
  end;
end;

function ReadDataDirFromJson(const FileName: String): String;
begin
  Result := ReadJsonString(FileName, 'data_dir');
end;

function JsonEscape(const S: String): String;
begin
  Result := S;
  StringChangeEx(Result, '\', '\\', True);
  StringChangeEx(Result, '"', '\"', True);
end;

function ParamSwitchExists(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/' + Name) = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

{ ---------- prerequisite detection ---------- }

function WebView2Installed: Boolean;
var
  Pv: String;
begin
  Result := False;
  if RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2Guid, 'pv', Pv) or
     RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2Guid, 'pv', Pv) then
    Result := (Pv <> '') and (Pv <> '0.0.0.0');
end;

function VCRedistInstalled: Boolean;
var
  Installed: Cardinal;
begin
  Result := False;
  if RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed) and (Installed = 1) then
    Result := True
  else if RegQueryDWordValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed) and (Installed = 1) then
    Result := True
  else
    Result := FileExists(ExpandConstant('{sys}\msvcp140.dll'));
end;

function OnDownloadProgress(const Url, FileName: String; const Progress, ProgressMax: Int64): Boolean;
begin
  Result := True;
end;

{ Runs an installer; falls back to an elevated launch (UAC) when it requires administrator rights. }
function RunPrereq(const FileName, Params: String): Integer;
var
  Code: Integer;
begin
  Result := -1;
  if Exec(FileName, Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Result := Code
  else if Code = 740 then  { ERROR_ELEVATION_REQUIRED }
  begin
    if ShellExec('runas', FileName, Params, '', SW_SHOW, ewWaitUntilTerminated, Code) then
      Result := Code;
  end;
  Log(Format('Prerequisite %s %s -> %d', [FileName, Params, Result]));
end;

function DownloadAndRun(const Url, FileName, Params, What: String): Boolean;
var
  Target: String;
  Code: Integer;
begin
  Result := False;
  Target := ExpandConstant('{tmp}\') + FileName;
  DownloadPage.Clear;
  DownloadPage.Add(Url, FileName, '');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Log('Download failed: ' + GetExceptionMessage);
      if not WizardSilent then
        SuppressibleMsgBox('Could not download ' + What + ':'#13#10 + GetExceptionMessage + #13#10#13#10 +
          'Setup will continue without it. You can install it manually later.', mbError, MB_OK, IDOK);
      Exit;
    end;
  finally
    DownloadPage.Hide;
  end;
  Code := RunPrereq(Target, Params);
  Result := (Code = 0) or (Code = 3010) or (Code = 1641);
  if (not Result) and (not WizardSilent) then
    SuppressibleMsgBox(What + ' did not finish installing (exit code ' + IntToStr(Code) + ').'#13#10 +
      'Setup will continue; you can install it manually later.', mbInformation, MB_OK, IDOK);
end;

function AskPrereq(const Question: String): Boolean;
begin
  if WizardSilent then
    Result := ParamSwitchExists('INSTALLPREREQS')
  else
    Result := MsgBox(Question, mbConfirmation, MB_YESNO) = IDYES;
end;

{ ---------- wizard ---------- }

procedure InitializeWizard;
var
  DefaultData, FromCmd, Previous: String;
begin
  DataPage := CreateInputDirPage(wpSelectDir, 'Data folder',
    'Where should {#AppName} keep your data?',
#ifdef Lite
    'This folder holds your settings and the mods you build. ' +
    'If you also have the full WOT G.I.M, keep its folder here: both then share your graphics settings.' + #13#10#13#10 +
#else
    'This folder holds your settings, the mods you build and the upscaled-texture cache. ' +
    'The cache can grow to 10 GB or more, so choose a drive with plenty of free space.' + #13#10#13#10 +
#endif
    'It is kept when you update or uninstall.',
    False, '');
  DataPage.Add('Data folder:');

  DefaultData := ExpandConstant('{localappdata}\WOT-GIM');
  FromCmd := ExpandConstant('{param:DATADIR|}');
  Previous := GetPreviousData('DataDir', '');
  if Previous = '' then
    Previous := ReadDataDirFromJson(AddBackslash(WizardDirValue) + 'install.json');
  { The other edition is installed: use its folder. Setup stores SetPreviousData values under this name. }
  if Previous = '' then
    RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#OtherAppGuid}_is1',
      'Inno Setup CodeFile: DataDir', Previous);
  if FromCmd <> '' then
    DataPage.Values[0] := FromCmd
  else if Previous <> '' then
    DataPage.Values[0] := Previous
  else
    DataPage.Values[0] := DefaultData;

  DownloadPage := CreateDownloadPage('Installing prerequisites', 'Downloading required components...',
    @OnDownloadProgress);
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'DataDir', DataPage.Values[0]);
end;

function IsAbsolutePath(const Dir: String): Boolean;
var
  Rest: String;
begin
  Result := False;
  if Length(Dir) >= 3 then
  begin
    if (((Dir[1] >= 'A') and (Dir[1] <= 'Z')) or ((Dir[1] >= 'a') and (Dir[1] <= 'z'))) and (Dir[2] = ':') and (Dir[3] = '\') then
    begin
      Result := True;
      Exit;
    end;
  end;
  { Allow UNC paths like \\server\share\WOT-GIM }
  if (Length(Dir) >= 5) and (Dir[1] = '\') and (Dir[2] = '\') and (Dir[3] <> '\') then
  begin
    Rest := Copy(Dir, 3, Length(Dir));
    Result := Pos('\', Rest) > 1;
  end;
end;

function ValidateDataDir(var Err: String): Boolean;
var
  Dir, AppDir: String;
begin
  Result := False;
  Dir := RemoveBackslashUnlessRoot(Trim(DataPage.Values[0]));
  AppDir := RemoveBackslashUnlessRoot(ExpandFileName(WizardDirValue));
  if not IsAbsolutePath(Dir) then
  begin
    Err := 'Please enter a full folder path, for example C:\WOT-GIM.';
    Exit;
  end;
  Dir := RemoveBackslashUnlessRoot(ExpandFileName(Dir));
  if (CompareText(Dir, AppDir) = 0) or (CompareText(Copy(Dir, 1, Length(AppDir) + 1), AppDir + '\') = 0) then
    Err := 'The data folder must be outside the program folder, because the program folder is removed on uninstall.'
  else
  begin
    Result := True;
    DataPage.Values[0] := Dir;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Err: String;
#ifndef Lite
  FreeMB, TotalMB: Cardinal;
  Drive: String;
#endif
begin
  Result := True;
  if CurPageID = DataPage.ID then
  begin
    if not ValidateDataDir(Err) then
    begin
      MsgBox(Err, mbError, MB_OK);
      Result := False;
      Exit;
    end;
#ifndef Lite
    Drive := ExtractFileDrive(DataPage.Values[0]);
    if Drive <> '' then
    begin
      Drive := AddBackslash(Drive);
      if GetSpaceOnDisk(Drive, True, FreeMB, TotalMB) and (FreeMB < MinFreeGB * 1024) then
        Result := MsgBox(Format('Drive %s has only %d GB free. The texture cache can grow beyond 10 GB, ' +
          'and %d GB or more is recommended.'#13#10#13#10'Use this folder anyway?', [Drive, FreeMB div 1024, MinFreeGB]),
          mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
    end;
#endif
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Err: String;
begin
  Result := '';
  if not ValidateDataDir(Err) then
  begin
    Result := Err;
    Exit;
  end;

  NeedWebView2 := (not WebView2Installed) and
    AskPrereq('Microsoft Edge WebView2 Runtime was not found.'#13#10#13#10 +
      '{#AppName} uses it to show its own window. Without it the app opens in your web browser instead.'#13#10#13#10 +
      'Download and install it now?');
#ifndef Lite
  NeedVCRedist := (not VCRedistInstalled) and
    AskPrereq('The Microsoft Visual C++ 2015-2022 (x64) runtime was not found.'#13#10#13#10 +
      'It is needed later by DirectML and ONNX Runtime for AI upscaling. Windows will ask for administrator approval.'#13#10#13#10 +
      'Download and install it now?');
#endif

  if NeedWebView2 then
    DownloadAndRun(WebView2Url, 'MicrosoftEdgeWebview2Setup.exe', '/silent /install', 'Microsoft Edge WebView2 Runtime');
  if NeedVCRedist then
    DownloadAndRun(VCRedistUrl, 'vc_redist.x64.exe', '/install /quiet /norestart', 'Microsoft Visual C++ Runtime');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Json: TArrayOfString;
  DataDir: String;
begin
  if CurStep = ssPostInstall then
  begin
    DataDir := DataPage.Values[0];
    if not ForceDirectories(DataDir) then
      MsgBox('Could not create the data folder:'#13#10 + DataDir + #13#10#13#10 +
        'The app will try to create it on first start.', mbError, MB_OK);
    SetArrayLength(Json, 1);
    Json[0] := '{"data_dir": "' + JsonEscape(DataDir) + '", "version": "{#AppVersion}"}';
    if not SaveStringsToUTF8File(ExpandConstant('{app}\install.json'), Json, False) then
      MsgBox('Could not write install.json in the program folder.', mbError, MB_OK);
  end;
end;

{ ---------- uninstall ---------- }

function InitializeUninstall: Boolean;
var
  Py, Restore: String;
  Code: Integer;
begin
  Result := True;
  Py := ExpandConstant('{app}\python\python.exe');
  Restore := ExpandConstant('{app}\unified\uninstall_restore.py');
  if not (FileExists(Py) and FileExists(Restore)) then
  begin
    Log('Restore skipped: program files missing');
    Exit;
  end;

  { Removing files under a running interpreter or host leaves a half-deleted install, so stop here instead. }
  if Exec(Py, '-B "' + ExpandConstant('{app}\unified\running_instances.py') + '" "' +
          RemoveBackslashUnlessRoot(ExpandConstant('{app}\python')) + '" "' +
          ExpandConstant('{app}\wot-gim.exe') + '"',
          ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 3) then
  begin
    SuppressibleMsgBox('{#AppName} is still running.'#13#10#13#10 +
      'Close it (including the tray icon and the shadow tool), then run the uninstaller again.',
      mbError, MB_OK, IDOK);
    Result := False;
    Exit;
  end;

  if not Exec(Py, '-B "' + Restore + '"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  if Code = 4 then
  begin
    { The settings file is damaged and Apply recorded no game folder, so it is unknown. A silent run cannot ask and stops. }
    if UninstallSilent then
    begin
      Log('Uninstall cancelled: the settings file cannot be read, so the game files were not restored');
      Result := False;
    end
    else
      Result := SuppressibleMsgBox('{#AppName} cannot read its settings file, so it cannot restore the game files.'#13#10#13#10 +
        'Continue uninstalling without restoring? Mod files may stay in the World of Tanks folder; ' +
        'the game''s own file check or a reinstall of the game removes them.',
        mbError, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
  end
  else if Code <> 0 then
  begin
    SuppressibleMsgBox('{#AppName} could not restore the stock game files (exit code ' + IntToStr(Code) + ').'#13#10#13#10 +
      'Close World of Tanks (and the launcher) completely, then run the uninstaller again.'#13#10#13#10 +
      'Uninstall has been cancelled so your game is not left with half-removed mods.',
      mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

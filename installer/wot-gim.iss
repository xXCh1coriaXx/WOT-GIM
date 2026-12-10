; Inno Setup 6 script for WOT G.I.M. Built by installer/build_installer.py, which passes
; AppVersion, StageDir, OutputDir and OutputBase with /D.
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

#define AppName "WOT G.I.M"
#define AppUserModelID "WOT.GIM.Desktop"

[Setup]
AppId={{6F0B8C7A-3D52-4E1B-9A47-5C2E8D1F7B93}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\WOT G.I.M
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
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
Source: "{#StageDir}\*"; DestDir: "{app}"; Excludes: "\wot-perf,\shadows\dist\proxy\d3d11.pdb"; \
  Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#StageDir}\wot-perf\*"; DestDir: "{app}\wot-perf"; Check: WantWotPerf; Flags: ignoreversion
; Lets WoT Perf name the functions of the proxy.
Source: "{#StageDir}\shadows\dist\proxy\d3d11.pdb"; DestDir: "{app}\shadows\dist\proxy"; Check: WantWotPerf; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; \
  Parameters: """{app}\unified\web_gui.py"" --desktop --tray"; WorkingDir: "{app}"; \
  IconFilename: "{app}\unified\gui_static\favicon.ico"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; \
  Parameters: """{app}\unified\web_gui.py"" --desktop --tray"; WorkingDir: "{app}"; \
  IconFilename: "{app}\unified\gui_static\favicon.ico"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\unified\web_gui.py"" --desktop --tray"; \
  WorkingDir: "{app}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Runtime-added files (pip-installed OpenVINO, downloaded tools, deployed proxy build, ...).
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\tools"
Type: filesandordirs; Name: "{app}\wot-perf"
Type: filesandordirs; Name: "{app}\shadows\dist"
Type: files; Name: "{app}\install.json"
Type: filesandordirs; Name: "{app}\unified\__pycache__"
Type: filesandordirs; Name: "{app}\textures\scripts\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\__pycache__"
Type: filesandordirs; Name: "{app}\shadows\proxy\__pycache__"

[Code]
const
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';
  VCRedistUrl = 'https://aka.ms/vs/17/release/vc_redist.x64.exe';
  WebView2Guid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  MinFreeGB = 20;

var
  DataPage: TInputDirWizardPage;
  WotPerfPage: TInputOptionWizardPage;
  DownloadPage: TDownloadWizardPage;
  UninstDataDir: String;
  NeedWebView2, NeedVCRedist: Boolean;

{ ---------- helpers shared by installer and uninstaller ---------- }

function ReadJsonString(const FileName, Key: String): String;
var
  Raw: AnsiString;
  S: String;
  P, I: Integer;
  Ch: Char;
begin
  Result := '';
  if not LoadStringFromFile(FileName, Raw) then Exit;
  S := String(Raw);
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

function IsSafeDeleteTarget(const Dir: String): Boolean;
begin
  { never wipe a drive root or something that is clearly not a dedicated folder }
  Result := (Length(RemoveBackslashUnlessRoot(Dir)) > 3) and
            (CompareText(RemoveBackslashUnlessRoot(Dir), ExpandConstant('{userprofile}')) <> 0);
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

function WantWotPerf: Boolean;
begin
  Result := WotPerfPage.SelectedValueIndex = 0;
end;

procedure InitializeWizard;
var
  DefaultData, FromCmd, Previous: String;
begin
  DataPage := CreateInputDirPage(wpSelectDir, 'Data folder',
    'Where should {#AppName} keep your data?',
    'This folder holds your settings, the mods you build and the upscaled-texture cache. ' +
    'The cache can grow to 10 GB or more, so choose a drive with plenty of free space.' + #13#10#13#10 +
    'It is kept when you uninstall or update unless you choose otherwise.',
    False, '');
  DataPage.Add('Data folder:');

  DefaultData := ExpandConstant('{localappdata}\WOT-GIM');
  FromCmd := ExpandConstant('{param:DATADIR|}');
  Previous := GetPreviousData('DataDir', '');
  if Previous = '' then
    Previous := ReadDataDirFromJson(AddBackslash(WizardDirValue) + 'install.json');
  if FromCmd <> '' then
    DataPage.Values[0] := FromCmd
  else if Previous <> '' then
    DataPage.Values[0] := Previous
  else
    DataPage.Values[0] := DefaultData;

  WotPerfPage := CreateInputOptionPage(DataPage.ID, 'WoT Perf',
    'Do you also want the performance analyzer?',
    'WoT Perf is an optional companion app. It plays a replay, records what costs CPU time, and writes a report ' +
    'that you or an AI agent can use to find what slows the game down.' + #13#10#13#10 +
    'It asks for administrator access when you open it, and it needs RivaTuner Statistics Server.',
    True, False);
  WotPerfPage.Add('Yes, install WoT Perf');
  WotPerfPage.Add('No, only {#AppName}');
  { /WOTPERF=1 or 0 answers it for a silent install. An update keeps the last answer. }
  if ExpandConstant('{param:WOTPERF|' + GetPreviousData('WotPerf', '0') + '}') = '1' then
    WotPerfPage.SelectedValueIndex := 0
  else
    WotPerfPage.SelectedValueIndex := 1;

  DownloadPage := CreateDownloadPage('Installing prerequisites', 'Downloading required components...',
    @OnDownloadProgress);
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'DataDir', DataPage.Values[0]);
  SetPreviousData(PreviousDataKey, 'WotPerf', IntToStr(1 - WotPerfPage.SelectedValueIndex));
end;

function ValidateDataDir(var Err: String): Boolean;
var
  Dir, AppDir: String;
begin
  Result := False;
  Dir := RemoveBackslashUnlessRoot(Trim(DataPage.Values[0]));
  AppDir := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  if (Length(Dir) < 3) or (Dir[2] <> ':') or (Dir[3] <> '\') then
    Err := 'Please enter a full folder path, for example C:\WOT-GIM.'
  else if (CompareText(Dir, AppDir) = 0) or (CompareText(Copy(Dir, 1, Length(AppDir) + 1), AppDir + '\') = 0) then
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
  FreeMB, TotalMB: Cardinal;
  Drive: String;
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
    Drive := ExtractFileDrive(DataPage.Values[0]) + '\';
    if GetSpaceOnDisk(Drive, True, FreeMB, TotalMB) and (FreeMB < MinFreeGB * 1024) then
      Result := MsgBox(Format('Drive %s has only %d GB free. The texture cache can grow beyond 10 GB, ' +
        'and %d GB or more is recommended.'#13#10#13#10'Use this folder anyway?', [Drive, FreeMB div 1024, MinFreeGB]),
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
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
  NeedVCRedist := (not VCRedistInstalled) and
    AskPrereq('The Microsoft Visual C++ 2015-2022 (x64) runtime was not found.'#13#10#13#10 +
      'It is needed later by OpenVINO (NPU/CPU upscaling). Windows will ask for administrator approval.'#13#10#13#10 +
      'Download and install it now?');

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
  { The user doesn't want it any more. Its recordings are in the data folder, so they stay. }
  if (CurStep = ssInstall) and (not WantWotPerf) and DirExists(ExpandConstant('{app}\wot-perf')) and
     (not DelTree(ExpandConstant('{app}\wot-perf'), True, True, True)) then
    SuppressibleMsgBox('WoT Perf could not be removed completely. Close it and run Setup again.', mbInformation, MB_OK, IDOK);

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
  Py, Core, GameDir: String;
  Code: Integer;
begin
  Result := True;
  UninstDataDir := ReadDataDirFromJson(ExpandConstant('{app}\install.json'));  { before files are removed }

  Py := ExpandConstant('{app}\python\python.exe');
  Core := ExpandConstant('{app}\unified\unified_core.py');
  if not (FileExists(Py) and FileExists(Core)) then
  begin
    Log('Restore skipped: program files missing');
    Exit;
  end;

  { Removing files under a running interpreter leaves a half-deleted install, so stop here instead. }
  if Exec(Py, '"' + ExpandConstant('{app}\unified\running_instances.py') + '" "' + ExpandConstant('{app}\python') + '" "' + ExpandConstant('{app}\wot-perf') + '"',
          ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 3) then
  begin
    SuppressibleMsgBox('{#AppName} is still running.'#13#10#13#10 +
      'Close it (including the tray icon, the shadow tool and WoT Perf), then run the uninstaller again.',
      mbError, MB_OK, IDOK);
    Result := False;
    Exit;
  end;

  { Nothing to restore when the app never had a game folder configured, or it no longer exists. }
  if UninstDataDir <> '' then
    GameDir := ReadJsonString(AddBackslash(UninstDataDir) + 'config.json', 'game_dir')
  else
    GameDir := '';
  if (UninstDataDir = '') or (not FileExists(AddBackslash(UninstDataDir) + 'config.json')) or
     ((GameDir <> '') and (not DirExists(GameDir))) then
  begin
    Log('Restore skipped: no configured game folder');
    Exit;
  end;

  if (not Exec(Py, '"' + Core + '" --stock', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code)) or (Code <> 0) then
  begin
    SuppressibleMsgBox('{#AppName} could not restore the stock game files (exit code ' + IntToStr(Code) + ').'#13#10#13#10 +
      'Close World of Tanks (and the launcher) completely, then run the uninstaller again.'#13#10#13#10 +
      'Uninstall has been cancelled so your game is not left with half-removed mods.',
      mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and (UninstDataDir <> '') and DirExists(UninstDataDir) and
     (not UninstallSilent) and IsSafeDeleteTarget(UninstDataDir) then
  begin
    if MsgBox('Also delete your {#AppName} data folder?'#13#10#13#10 + UninstDataDir + #13#10#13#10 +
        'It contains your settings, built mods and the texture cache. This cannot be undone.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(UninstDataDir, True, True, True);
  end;
end;

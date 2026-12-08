; Inno Setup script for GabeSetup.exe. Build with packaging/windows/build.ps1.
; Installs per user (no admin prompt) into %LOCALAPPDATA%\Programs\Gabe, and the Microsoft Edge
; WebView2 runtime Gabe's window needs if this PC doesn't have it yet.
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef FileVersion
  #define FileVersion "0.1.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\windows\Gabe"
#endif
#ifndef OutDir
  #define OutDir "..\..\dist\windows"
#endif

[Setup]
AppId={{6F1D5C0E-3B8A-4C55-9A57-2E4B1C9D7A10}
AppName=Gabe
AppVersion={#AppVersion}
AppPublisher=Dogpatch Labs
AppPublisherURL=https://github.com/Kilo27/gabe
VersionInfoVersion={#FileVersion}
VersionInfoProductName=Gabe
DefaultDirName={localappdata}\Programs\Gabe
DefaultGroupName=Gabe
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutDir}
OutputBaseFilename=GabeSetup
SetupIconFile=Gabe.ico
UninstallDisplayIcon={app}\Gabe.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Gabe"; Filename: "{app}\Gabe.exe"
Name: "{autodesktop}\Gabe"; Filename: "{app}\Gabe.exe"; Tasks: desktopicon

[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing Microsoft Edge WebView2..."; Check: WebView2Downloaded; Flags: waituntilterminated
Filename: "{app}\Gabe.exe"; Description: "{cm:LaunchProgram,Gabe}"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';  // Microsoft's Evergreen bootstrapper
  WebView2Key = '\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

var
  DownloadPage: TDownloadWizardPage;

function HasVersion(Root: Integer; Key: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0');
end;

// Microsoft's documented checks for an installed WebView2 runtime (per machine or per user).
function WebView2Installed: Boolean;
begin
  Result := HasVersion(HKLM, 'SOFTWARE\WOW6432Node' + WebView2Key) or HasVersion(HKLM, 'SOFTWARE' + WebView2Key)
    or HasVersion(HKCU, 'Software' + WebView2Key);
end;

function WebView2Downloaded: Boolean;
begin
  Result := FileExists(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'));
end;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage(SetupMessage(msgWizardPreparing), SetupMessage(msgPreparingDesc), nil);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpReady) and not WebView2Installed then begin
    DownloadPage.Clear;
    DownloadPage.Add(WebView2Url, 'MicrosoftEdgeWebview2Setup.exe', '');
    DownloadPage.Show;
    try
      try
        DownloadPage.Download;
      except
        SuppressibleMsgBox('Couldn''t download Microsoft Edge WebView2, which Gabe needs to show its window. ' +
          'Install it from microsoft.com, then open Gabe.' + #13#10#13#10 + GetExceptionMessage, mbError, MB_OK, IDOK);
      end;
    finally
      DownloadPage.Hide;
    end;
  end;
end;

// Gabe can add itself to the programs that open at sign-in (Settings); don't leave that behind.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    RegDeleteValue(HKCU, RunKey, 'Gabe');
end;

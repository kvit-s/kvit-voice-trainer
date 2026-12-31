; Inno Setup script for the Windows installer. installer.py compiles it with
; the files of the tested kvit-voice-trainer.zip:
;   ISCC.exe /DVersion=1.0.0 /DStageDir=<unpacked zip> /DOutputDir=<folder> installer.iss
;
; It installs for the current user, without an administrator prompt. The
; trainer keeps pairings in "state" and manual training in "work" beside its
; launcher, so the folder has to stay writable.

#ifndef Version
  #error Pass /DVersion=
#endif
#ifndef StageDir
  #error Pass /DStageDir=
#endif
#ifndef OutputDir
  #error Pass /DOutputDir=
#endif
#define Name "Kvit Voice Trainer"

[Setup]
; Never change AppId. It lets a new version replace the installed one.
AppId={{C5A0B8E4-6E0B-4D7B-9C1E-2F4B7A93D618}
AppName={#Name}
AppVersion={#Version}
AppPublisher=Kvit
AppPublisherURL=https://github.com/kvit-s/kvit-voice-trainer
AppSupportURL=https://github.com/kvit-s/kvit-voice-trainer
DefaultDirName={autopf}\{#Name}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
SetupIconFile=trainer.ico
UninstallDisplayIcon={app}\trainer.ico
UninstallDisplayName={#Name}
Compression=lzma2/normal
SolidCompression=yes
LZMAUseSeparateProcess=yes
OutputDir={#OutputDir}
OutputBaseFilename=Kvit-Voice-Trainer-setup

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Replace the program files whole when updating. Leave "state" and "work".
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\cache"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\voices"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "trainer.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; The launcher sets the environment, starts the window and closes.
Name: "{autoprograms}\{#Name}"; Filename: "{app}\kvit-voice-trainer.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\trainer.ico"; Flags: runminimized
Name: "{autodesktop}\{#Name}"; Filename: "{app}\kvit-voice-trainer.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\trainer.ico"; Flags: runminimized; Tasks: desktopicon

[Run]
Filename: "{app}\kvit-voice-trainer.cmd"; Description: "{cm:LaunchProgram,{#Name}}"; Flags: postinstall nowait skipifsilent shellexec runminimized

[UninstallDelete]
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\cache"
Type: filesandordirs; Name: "{app}\python"

[Code]
procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Folder: String;
begin
  if (Step <> usPostUninstall) or UninstallSilent then
    exit;
  Folder := ExpandConstant('{app}');
  if not (DirExists(Folder + '\state') or DirExists(Folder + '\work')) then
    exit;
  if MsgBox('Also delete paired Echo Show devices and voice models?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    DelTree(Folder + '\state', True, True, True);
    DelTree(Folder + '\work', True, True, True);
    RemoveDir(Folder);
  end;
end;

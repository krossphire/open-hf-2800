; Inno Setup 6 script for open-hf-2800 (Windows x64, per-user install, no admin required)

#ifndef AppVersion
  #define AppVersion "0.3.2"
#endif
#ifndef NumericVersion
  #define NumericVersion "0.3.2.0"
#endif
#ifndef StageDir
  #error "StageDir preprocessor define is required"
#endif
#ifndef OutputDir
  #error "OutputDir preprocessor define is required"
#endif
#ifndef OutputBaseFilename
  #define OutputBaseFilename "open-hf-2800-" + AppVersion + "-windows-x64-setup"
#endif

[Setup]
AppId={{8E6B3B5F-2F46-4F1D-9A74-5C0D6B1D2800}
AppName=open-hf-2800
AppVersion={#AppVersion}
AppVerName=open-hf-2800 {#AppVersion}
VersionInfoVersion={#NumericVersion}
AppPublisher=open-hf-2800 (Upstream by NT7S, MIT)
AppPublisherURL=https://github.com/NT7S/open-hf-2800
AppSupportURL=https://github.com/krossphire/open-hf-2800
AppUpdatesURL=https://github.com/krossphire/open-hf-2800/releases
DefaultDirName={autopf}\open-hf-2800
DefaultGroupName=open-hf-2800
AllowNoIcons=yes
LicenseFile={#StageDir}\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBaseFilename}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\ohf-gui.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\open-hf-2800"; Filename: "{app}\ohf-gui.exe"; WorkingDir: "{app}"
Name: "{group}\open-hf-2800 Command Prompt (CLI & Hamlib)"; Filename: "{cmd}"; Parameters: "/k set ""PATH={app};{app}\hamlib;%PATH%"" && echo open-hf-2800 CLI and Hamlib rigctld ready. Try: ohf-daemon --list-audio or rigctld -l"; WorkingDir: "{userdocs}"
Name: "{group}\Windows Setup Guide"; Filename: "{win}\notepad.exe"; Parameters: """{app}\WINDOWS.md"""; WorkingDir: "{app}"
Name: "{group}\Uninstall open-hf-2800"; Filename: "{uninstallexe}"
Name: "{autodesktop}\open-hf-2800"; Filename: "{app}\ohf-gui.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\ohf-gui.exe"; Description: "{cm:LaunchProgram,open-hf-2800}"; Flags: nowait postinstall skipifsilent

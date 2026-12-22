; Inno Setup script: one Setup.exe that installs for the current user, no admin
; rights needed, puts the app on the desktop and Start menu, and replaces whatever
; version was there before. Never change AppId, or upgrades install side by side.
#ifndef Version
  #define Version "dev"
#endif
#define Name "Option Structure Scanner"
#define Exe "NIFTY-Option-Scanner.exe"

[Setup]
AppId={{6F0B6C1E-3B0B-4C55-9C2B-0E9D0B7B52A4}
AppName={#Name}
AppVersion={#Version}
DefaultDirName={autopf}\{#Name}
PrivilegesRequired=lowest
DisableDirPage=yes
DisableProgramGroupPage=yes
CloseApplications=force
OutputDir=dist
OutputBaseFilename=NIFTY-Option-Scanner-Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#Exe}

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\NIFTY-Option-Scanner\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autodesktop}\{#Name}"; Filename: "{app}\{#Exe}"
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Exe}"

[Run]
Filename: "{app}\{#Exe}"; Description: "Open {#Name}"; Flags: nowait postinstall skipifsilent

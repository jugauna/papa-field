; Instalador de Papa Field (Inno Setup 6). Lo compila construir.ps1:
;   ISCC /DVersion=0.6.0 /DOrigen=<dist\Papa Field> /DSalida=<carpeta> papa-field.iss
;
; Se instala para el usuario, sin administrador, en %LOCALAPPDATA%\Programs\Papa Field, y queda en
; Configuración → Aplicaciones → Aplicaciones instaladas para desinstalarla. Las actualizaciones
; del portal corren este mismo instalador en silencio.

#ifndef Version
  #error Falta /DVersion
#endif

[Setup]
; No cambiar nunca: Windows reconoce las versiones nuevas como la misma aplicación por este id.
AppId={{44FBB502-C4B4-48E4-BF9E-120C560F5400}
AppName=Papa Field
AppVersion={#Version}
AppVerName=Papa Field {#Version}
AppPublisher=Papa Analytics
AppPublisherURL=https://papafield.jugauna.com
AppSupportURL=https://papafield.jugauna.com
VersionInfoVersion={#Version}
DefaultDirName={userpf}\Papa Field
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#Salida}
OutputBaseFilename=PapaField-{#Version}-windows-setup
SetupIconFile=papa-field.ico
UninstallDisplayIcon={app}\Papa Field.exe
UninstallDisplayName=Papa Field
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Si la app está abierta, el instalador la cierra (también en las actualizaciones silenciosas).
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "escritorio"; Description: "Crear un acceso directo en el escritorio"

[InstallDelete]
; PyInstaller deja todo en _internal: se borra antes de copiar la versión nueva para que no
; queden módulos de la anterior.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Origen}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Papa Field"; Filename: "{app}\Papa Field.exe"; IconFilename: "{app}\papa-field.ico"
Name: "{userdesktop}\Papa Field"; Filename: "{app}\Papa Field.exe"; IconFilename: "{app}\papa-field.ico"; Tasks: escritorio

[Run]
Filename: "{app}\Papa Field.exe"; Description: "Abrir Papa Field"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
// Los proyectos nunca se borran al desinstalar: un "Sí" apurado no puede llevarse los lotes.
// Solo se avisa dónde quedan, para borrarlos a mano si de verdad hace falta.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Datos: String;
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    Datos := ExpandConstant('{localappdata}\Papa Field');
    if DirExists(Datos) then
      MsgBox('Papa Field se desinstaló. Tus proyectos, el Depósito y los informes quedan guardados en:' + #13#10#13#10 +
             Datos + #13#10#13#10 +
             'Si volvés a instalar Papa Field, los encuentra ahí.',
             mbInformation, MB_OK);
  end;
end;

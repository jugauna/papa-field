; Instalador de Papa Field (Inno Setup 6). Lo compila construir.ps1:
;   ISCC /DVersion=0.6.0 /DOrigen=<dist\Papa Field> /DSalida=<carpeta> papa-field.iss
;
; Desde la 0.9.0 la app no tiene .exe propio: es el Python oficial (python\pythonw.exe, firmado por
; la Python Software Foundation) con el código en src\ y web\. El Control inteligente de
; aplicaciones bloqueaba cada Papa Field.exe nuevo sin firma.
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
UninstallDisplayIcon={app}\papa-field.ico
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
; Lo de la versión anterior se borra antes de copiar la nueva, para que no queden módulos viejos:
; las carpetas de ahora y lo que dejaba PyInstaller hasta la 0.8.
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\src"
Type: filesandordirs; Name: "{app}\web"
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\Papa Field.exe"

[Files]
Source: "{#Origen}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; El mismo AppUserModelID que fija la app: la ventana se agrupa con el acceso directo en la barra.
Name: "{userprograms}\Papa Field"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m papa_field"; WorkingDir: "{app}"; IconFilename: "{app}\papa-field.ico"; AppUserModelID: "PapaField.Escritorio.1"
Name: "{userdesktop}\Papa Field"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m papa_field"; WorkingDir: "{app}"; IconFilename: "{app}\papa-field.ico"; AppUserModelID: "PapaField.Escritorio.1"; Tasks: escritorio

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-m papa_field"; WorkingDir: "{app}"; Description: "Abrir Papa Field"; Flags: nowait postinstall skipifsilent
; Actualización desde la app (en silencio): se abre la versión nueva. /NOABRIR lo evita (construir.ps1).
Filename: "{app}\python\pythonw.exe"; Parameters: "-m papa_field"; WorkingDir: "{app}"; Flags: nowait; Check: AbrirDespues

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function AbrirDespues: Boolean;
var
  I: Integer;
begin
  Result := WizardSilent;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/NOABRIR') = 0 then
      Result := False;
end;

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

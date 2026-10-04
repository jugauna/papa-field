"""Instalar, actualizar y desinstalar Papa Field en Windows sin ningún .exe propio.

El Control inteligente de aplicaciones de Windows bloquea cada .exe nuevo sin firma: le pasó a
Papa Field.exe de PyInstaller y después al instalador de Inno Setup. Todo lo hace el Python
oficial de la app (python.exe/pythonw.exe, firmados por la Python Software Foundation):

    Instalar Papa Field.cmd               → python -m papa_field.instalar          (primera vez)
    la app, al actualizar                 → pythonw -m papa_field.instalar --esperar <pid>
    Configuración → Aplicaciones → Desinstalar → pythonw -m papa_field.instalar --desinstalar

Se instala para el usuario, sin administrador, en %LOCALAPPDATA%\\Programs\\Papa Field, con la
misma forma que el repo (python\\, src\\, web\\). Los proyectos nunca se tocan: viven en
%LOCALAPPDATA%\\Papa Field.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

NOMBRE = "Papa Field"
# La clave de "Aplicaciones instaladas". La de Inno Setup (hasta la 0.9.2) se borra al instalar.
CLAVE = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\PapaField"
CLAVE_INNO = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{44FBB502-C4B4-48E4-BF9E-120C560F5400}_is1"
CARPETAS = ("python", "src", "web", "instalador")
ARCHIVOS = ("papa-field.ico", "web_commit.txt")
# Lo que dejaba la instalación con PyInstaller e Inno Setup.
VIEJOS = ("_internal", "Papa Field.exe", "unins000.exe", "unins000.dat")
SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def destino_por_defecto() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / NOMBRE


def origen() -> Path:
    """La carpeta de la app desde donde corre este Python (la nueva, al instalar)."""
    return Path(__file__).resolve().parents[2]


def _anotar(texto: str) -> None:
    from papa_field.rutas import carpeta_datos

    with (carpeta_datos() / "actualizacion.log").open("a", encoding="utf-8") as registro:
        registro.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {texto}\n")


def _powershell(script: str, **variables: str) -> subprocess.CompletedProcess:
    entorno = dict(os.environ, **{f"PF_{k.upper()}": v for k, v in variables.items()})
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=entorno, capture_output=True, text=True, check=False, creationflags=SIN_VENTANA,
    )


def _esperar(pid: int, limite: float = 120.0) -> None:
    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        if _powershell("if (Get-Process -Id $env:PF_PID -ErrorAction SilentlyContinue) { 'si' }", pid=str(pid)).stdout.strip() != "si":
            return
        time.sleep(0.5)


def cerrar_procesos(destino: Path) -> None:
    """La app, Surco y Surco para la web corren con el Python de la carpeta: se cierran."""
    _powershell(
        "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
        "$_.ExecutablePath.StartsWith($env:PF_DESTINO, [StringComparison]::OrdinalIgnoreCase) } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
        destino=str(destino) + "\\",
    )
    time.sleep(1)


def copiar(desde: Path, destino: Path) -> None:
    """La versión instalada se aparta primero (renombrar es instantáneo) y se borra recién cuando
    la nueva quedó copiada entera. Si algo falla en el medio, vuelve la anterior."""
    destino.mkdir(parents=True, exist_ok=True)
    # Un nombre nuevo cada vez: Windows puede tardar en soltar la carpeta de la vez anterior
    # (quedaba "pendiente de borrar" y crearla de nuevo fallaba).
    for sobra in destino.glob(".anterior*"):
        shutil.rmtree(sobra, ignore_errors=True)
    anterior = destino / f".anterior-{time.strftime('%Y%m%d%H%M%S')}"
    anterior.mkdir()
    for nombre in CARPETAS + ARCHIVOS + VIEJOS:
        if (destino / nombre).exists():
            (destino / nombre).rename(anterior / nombre)
    try:
        for nombre in CARPETAS:
            shutil.copytree(desde / nombre, destino / nombre)
        for nombre in ARCHIVOS:
            shutil.copy2(desde / nombre, destino / nombre)
    except Exception:
        for nombre in CARPETAS + ARCHIVOS:
            nuevo = destino / nombre
            if nuevo.is_dir():
                shutil.rmtree(nuevo, ignore_errors=True)
            elif nuevo.exists():
                nuevo.unlink()
        for viejo in anterior.iterdir():
            viejo.rename(destino / viejo.name)
        shutil.rmtree(anterior, ignore_errors=True)
        raise
    shutil.rmtree(anterior, ignore_errors=True)


def accesos(destino: Path, escritorio: bool) -> None:
    script = (
        "$s = New-Object -ComObject WScript.Shell; "
        "foreach ($ruta in $env:PF_RUTAS.Split('|')) { if (-not $ruta) { continue }; "
        "$a = $s.CreateShortcut($ruta); $a.TargetPath = $env:PF_PYTHONW; $a.Arguments = '-m papa_field'; "
        "$a.WorkingDirectory = $env:PF_DESTINO; $a.IconLocation = $env:PF_ICONO; $a.Description = 'Papa Field'; $a.Save() }"
    )
    rutas = [Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{NOMBRE}.lnk"]
    if escritorio:
        rutas.append(Path(os.environ["USERPROFILE"]) / "Desktop" / f"{NOMBRE}.lnk")
    resultado = _powershell(
        script, rutas="|".join(str(r) for r in rutas), pythonw=str(destino / "python" / "pythonw.exe"),
        destino=str(destino), icono=str(destino / "papa-field.ico"),
    )
    if resultado.returncode != 0:
        raise RuntimeError(f"No se pudieron crear los accesos directos: {resultado.stderr.strip()[:300]}")


def _tamano_kb(carpeta: Path) -> int:
    return sum(p.stat().st_size for p in carpeta.rglob("*") if p.is_file()) // 1024


def registrar(destino: Path) -> None:
    """La entrada de Configuración → Aplicaciones → Aplicaciones instaladas."""
    import winreg

    import papa_field

    pythonw = destino / "python" / "pythonw.exe"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, CLAVE) as clave:
        for nombre, valor in (
            ("DisplayName", NOMBRE),
            ("DisplayVersion", papa_field.__version__),
            ("Publisher", "Papa Analytics"),
            ("URLInfoAbout", "https://papafield.jugauna.com"),
            ("DisplayIcon", str(destino / "papa-field.ico")),
            ("InstallLocation", str(destino)),
            ("UninstallString", f'"{pythonw}" -m papa_field.instalar --desinstalar'),
            ("QuietUninstallString", f'"{pythonw}" -m papa_field.instalar --desinstalar --silencio'),
        ):
            winreg.SetValueEx(clave, nombre, 0, winreg.REG_SZ, valor)
        for nombre, valor in (("NoModify", 1), ("NoRepair", 1), ("EstimatedSize", _tamano_kb(destino))):
            winreg.SetValueEx(clave, nombre, 0, winreg.REG_DWORD, valor)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, CLAVE_INNO)
    except OSError:
        pass


def abrir(destino: Path) -> None:
    banderas = getattr(subprocess, "DETACHED_PROCESS", 0) | SIN_VENTANA
    subprocess.Popen([str(destino / "python" / "pythonw.exe"), "-m", "papa_field"], cwd=destino,  # noqa: S603
                     close_fds=True, creationflags=banderas)


def instalar(destino: Path, esperar_pid: int | None = None, abrir_al_final: bool = True,
             escritorio: bool | None = None, marca: str = "") -> None:
    desde = origen()
    if desde.resolve() == destino.resolve():
        raise RuntimeError("Hay que instalar desde la carpeta descomprimida, no desde la instalada")
    _anotar(f"Arrancó {marca} · instalando desde {desde}")
    if esperar_pid:
        _esperar(esperar_pid)
    if escritorio is None:
        escritorio = (Path(os.environ["USERPROFILE"]) / "Desktop" / f"{NOMBRE}.lnk").exists() or not destino.exists()
    cerrar_procesos(destino)
    copiar(desde, destino)
    accesos(destino, escritorio)
    registrar(destino)
    _anotar("Instalada")
    if abrir_al_final:
        abrir(destino)


def desinstalar(destino: Path, silencio: bool = False) -> None:
    """Saca la app, los accesos y la entrada de Aplicaciones. Los proyectos quedan."""
    import ctypes
    import winreg

    from papa_field.rutas import carpeta_datos

    if not silencio:
        si = ctypes.windll.user32.MessageBoxW(None, "¿Desinstalar Papa Field? Tus proyectos no se borran.", NOMBRE, 0x24)
        if si != 6:  # IDYES
            return
    for acceso in (
        Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{NOMBRE}.lnk",
        Path(os.environ["USERPROFILE"]) / "Desktop" / f"{NOMBRE}.lnk",
        Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Papa Field - Surco para la web.lnk",
    ):
        acceso.unlink(missing_ok=True)
    for clave in (CLAVE, CLAVE_INNO):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, clave)
        except OSError:
            pass
    datos = carpeta_datos()
    # Este mismo Python está en la carpeta: la borra un cmd aparte cuando este proceso termina.
    subprocess.Popen(  # noqa: S603
        ["cmd", "/c", f'ping -n 4 127.0.0.1 >nul & rmdir /s /q "{destino}"'],
        close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | SIN_VENTANA,
    )
    if not silencio:
        ctypes.windll.user32.MessageBoxW(
            None, f"Papa Field se desinstaló. Tus proyectos, el Depósito y los informes quedan en:\n\n{datos}\n\n"
            "Si volvés a instalar Papa Field, los encuentra ahí.", NOMBRE, 0x40,
        )
    cerrar_procesos(destino)  # Surco para la web y la app abierta; este proceso termina enseguida


def main() -> None:
    parser = argparse.ArgumentParser(description="Instala, actualiza o desinstala Papa Field")
    parser.add_argument("--destino", type=Path, default=None)
    parser.add_argument("--esperar", type=int, default=None, help="pid de la app que se está actualizando")
    parser.add_argument("--sin-abrir", action="store_true")
    parser.add_argument("--desinstalar", action="store_true")
    parser.add_argument("--silencio", action="store_true")
    parser.add_argument("--marca", default="", help="para que la app sepa que la actualización arrancó")
    args = parser.parse_args()
    destino = args.destino or destino_por_defecto()
    try:
        if args.desinstalar:
            desinstalar(destino, args.silencio)
        else:
            instalar(destino, args.esperar, not args.sin_abrir, marca=args.marca)
            if not args.esperar and not args.sin_abrir:
                print(f"Papa Field quedó instalado en {destino}")
    except Exception as exc:  # noqa: BLE001 - se le muestra a la persona
        _anotar(f"Falló: {exc}")
        if args.esperar and not args.desinstalar and (destino / "python" / "pythonw.exe").is_file():
            abrir(destino)  # una actualización que falla deja abierta la versión que estaba
        if sys.stdout is not None:
            print(f"No se pudo: {exc}")
        else:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, f"No se pudo instalar Papa Field: {exc}", NOMBRE, 0x10)
        sys.exit(1)


if __name__ == "__main__":
    main()

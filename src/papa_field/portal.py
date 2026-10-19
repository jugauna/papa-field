"""Conexión con el portal de Papa Field (papa-portal): actualizaciones y aviso de errores.

La app funciona sin internet. Solo se conecta para buscar una versión nueva (y de paso traer la
licencia) y para mandar los errores inesperados que quedaron anotados (nada de proyectos ni
datos de campo).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import subprocess
import sys
import threading
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

import papa_field
from papa_field.rutas import carpeta_datos, raiz_instalada

PORTAL_URL = "https://papafield.jugauna.com"
ARCHIVO = "instalacion.json"
PENDIENTES = "errores-pendientes.jsonl"
COSIDOS = "cosidos-pendientes.jsonl"
MAX_PENDIENTES = 200
MAX_COSIDOS = 50
TIEMPO = httpx.Timeout(15.0, read=60.0)


class ErrorPortal(Exception):
    """Para mostrarle a la persona tal cual."""


class NecesitaIngresar(ErrorPortal):
    pass


def url_portal() -> str:
    return (os.environ.get("PAPA_FIELD_PORTAL") or PORTAL_URL).rstrip("/")


def plataforma() -> str:
    return "macos" if sys.platform == "darwin" else "windows"


def _cliente() -> httpx.Client:
    return httpx.Client(base_url=url_portal(), timeout=TIEMPO, follow_redirects=False)


# --- identidad de esta instalación ---------------------------------------------------------


def _ruta() -> Path:
    return carpeta_datos() / ARCHIVO


def leer() -> dict:
    """{'instalacion_id', 'token', 'usuario', 'nombre'}. El id se crea la primera vez y no cambia."""
    try:
        datos = json.loads(_ruta().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    if not datos.get("instalacion_id"):
        datos["instalacion_id"] = str(uuid.uuid4())
        _guardar(datos)
    return datos


def _guardar(datos: dict) -> None:
    ruta = _ruta()
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    temporal.replace(ruta)


def vinculada() -> bool:
    return bool(leer().get("token"))


def olvidar() -> None:
    datos = leer()
    for clave in ("token", "usuario", "nombre"):
        datos.pop(clave, None)
    _guardar(datos)


def datos_equipo(commit_web: str = "") -> dict:
    return {
        "equipo": platform.node()[:120],
        "plataforma": plataforma(),
        "sistema": f"{platform.system()} {platform.release()} ({platform.version()})"[:120],
        "version": papa_field.__version__,
        "commit_web": commit_web[:40],
    }


def _detalle(respuesta: httpx.Response) -> str:
    try:
        return str(respuesta.json().get("detail") or respuesta.reason_phrase)
    except ValueError:
        return respuesta.reason_phrase


def _pedir(metodo: str, ruta: str, **kwargs) -> httpx.Response:
    datos = leer()
    if not datos.get("token"):
        raise NecesitaIngresar("Ingresá con tu usuario del portal")
    try:
        with _cliente() as cliente:
            respuesta = cliente.request(metodo, ruta, headers={"Authorization": f"Bearer {datos['token']}"}, **kwargs)
    except httpx.HTTPError as exc:
        raise ErrorPortal(f"No hay conexión con el portal ({url_portal()})") from exc
    if respuesta.status_code == 401:
        olvidar()
        raise NecesitaIngresar(_detalle(respuesta))
    if respuesta.status_code >= 400:
        raise ErrorPortal(_detalle(respuesta))
    return respuesta


def ingresar(usuario: str, password: str, commit_web: str = "") -> dict:
    datos = leer()
    cuerpo = {"usuario": usuario, "password": password, "instalacion_id": datos["instalacion_id"], **datos_equipo(commit_web)}
    try:
        with _cliente() as cliente:
            respuesta = cliente.post("/api/v1/vincular", json=cuerpo)
    except httpx.HTTPError as exc:
        raise ErrorPortal(f"No hay conexión con el portal ({url_portal()})") from exc
    if respuesta.status_code >= 400:
        raise ErrorPortal(_detalle(respuesta))
    resultado = respuesta.json()
    datos.update(token=resultado["token"], usuario=resultado["usuario"], nombre=resultado.get("nombre", ""))
    _guardar(datos)
    _licencia(resultado)
    return datos


def _licencia(resultado: dict) -> None:
    """El portal manda la licencia firmada del usuario (o null) al ingresar y en cada búsqueda.
    Un portal viejo no manda el campo: se deja la que haya."""
    if "licencia" in resultado:
        from papa_field import licencia

        licencia.guardar_licencia(resultado["licencia"])


def buscar_actualizacion(commit_web: str = "") -> dict:
    """{'hay_nueva', 'ultima': {...} | None}. Además deja en el portal la versión de este equipo
    y trae la licencia."""
    resultado = _pedir("POST", "/api/v1/estado", json=datos_equipo(commit_web)).json()
    _licencia(resultado)
    return resultado


# --- descarga e instalación ----------------------------------------------------------------


def carpeta_descargas() -> Path:
    carpeta = carpeta_datos() / "actualizaciones"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


def bajar(ultima: dict, avance=None) -> Path:
    """Baja el instalador y comprueba el SHA-256 que publicó el portal."""
    datos = leer()
    if not datos.get("token"):
        raise NecesitaIngresar("Ingresá con tu usuario del portal")
    nombre = Path(ultima["archivo"]).name
    destino = carpeta_descargas() / nombre
    parcial = destino.with_name(nombre + ".parcial")
    digest = hashlib.sha256()
    recibido = 0
    try:
        with _cliente() as cliente, cliente.stream(
            "GET", ultima["url"], headers={"Authorization": f"Bearer {datos['token']}"}
        ) as respuesta:
            if respuesta.status_code == 401:
                olvidar()
                raise NecesitaIngresar("Esta instalación tiene que volver a ingresar")
            if respuesta.status_code >= 400:
                raise ErrorPortal(f"No se pudo bajar la versión ({respuesta.status_code})")
            with parcial.open("wb") as fh:
                for bloque in respuesta.iter_bytes(1024 * 1024):
                    fh.write(bloque)
                    digest.update(bloque)
                    recibido += len(bloque)
                    if avance:
                        avance(recibido, ultima.get("tamano") or 0)
    except httpx.HTTPError as exc:
        parcial.unlink(missing_ok=True)
        raise ErrorPortal("Se cortó la descarga. Probá de nuevo.") from exc
    if digest.hexdigest() != ultima.get("sha256"):
        parcial.unlink(missing_ok=True)
        raise ErrorPortal("El archivo bajado no coincide con el publicado. Probá de nuevo.")
    parcial.replace(destino)
    return destino


def puede_instalar() -> bool:
    """Solo la app instalada (Windows con su Python, o Papa Field.app) se reemplaza sola. La copia
    de desarrollo se actualiza con git."""
    if sys.platform == "darwin":
        return getattr(sys, "frozen", False) and _app_mac() is not None
    return sys.platform == "win32" and (raiz_instalada() is not None or getattr(sys, "frozen", False))


def _app_mac() -> Path | None:
    """La carpeta Papa Field.app donde está el ejecutable (Contents/MacOS/Papa Field)."""
    for padre in Path(sys.executable).resolve().parents:
        if padre.suffix == ".app":
            return padre
    return None


SCRIPT_MAC = """#!/bin/bash
log="{log}"
anotar() {{ echo "$(date +%Y-%m-%dT%H:%M:%S) $1" >> "$log"; }}
anotar "Arrancó {marca}"
for _ in $(seq 120); do kill -0 {pid} 2>/dev/null || break; sleep 0.5; done
# Si la app vieja sigue abierta, `open` la traería al frente en vez de abrir la nueva.
kill -9 {pid} 2>/dev/null && anotar "La app anterior no se cerraba: se cerró a la fuerza" && sleep 1
nuevo="{carpeta}/nuevo"
rm -rf "$nuevo" && mkdir -p "$nuevo"
if ditto -x -k "{zip}" "$nuevo" && [ -d "$nuevo/Papa Field.app" ]; then
  xattr -dr com.apple.quarantine "$nuevo/Papa Field.app" 2>/dev/null
  rm -rf "{app}.anterior"
  if mv "{app}" "{app}.anterior" && mv "$nuevo/Papa Field.app" "{app}"; then
    rm -rf "{app}.anterior"
    anotar "Instalada"
  else
    anotar "No se pudo reemplazar la app"
  fi
else
  anotar "No se pudo abrir el paquete"
fi
[ -d "{app}" ] || mv "{app}.anterior" "{app}"
rm -rf "$nuevo"
open "{app}"
"""


def _instalar_mac(archivo: Path) -> None:
    """Como en Windows, pero sin instalador: un bash aparte espera a que se cierre la app,
    cambia Papa Field.app por la del .zip (si algo falla, deja la anterior) y la abre."""
    if archivo.suffix.lower() != ".zip":
        raise ErrorPortal(f"El paquete no es una app de Mac: {archivo.name}")
    marca = uuid.uuid4().hex
    log = carpeta_datos() / "actualizacion.log"
    script = carpeta_descargas() / "instalar.sh"
    script.write_text(
        SCRIPT_MAC.format(log=log, marca=marca, pid=os.getpid(), carpeta=carpeta_descargas(), zip=archivo, app=_app_mac()),
        encoding="utf-8",
    )
    subprocess.Popen(["/bin/bash", str(script)], start_new_session=True, close_fds=True)  # noqa: S603
    if not _arranco(log, marca):
        raise ErrorPortal(f"No se pudo empezar la instalación. Cerrá Papa Field y abrí el paquete: {archivo}")


TAREA = "PapaField-actualizar"
SCRIPT = r"""
$log = "{log}"
function Anotar($texto) {{ Add-Content -Path $log -Value "$(Get-Date -Format s) $texto" -Encoding utf8 }}
Anotar "Arrancó {marca}"
Wait-Process -Id {pid} -Timeout 120 -ErrorAction SilentlyContinue
Anotar "Instalando {setup}"
$proceso = Start-Process -FilePath "{setup}" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/LOG=`"{log_setup}`"" -PassThru
# Solo el instalador: con -Wait también esperaría a la app que el instalador abre al terminar.
$proceso.WaitForExit()
Anotar "Instalador terminó con código $($proceso.ExitCode)"
# El instalador abre la versión nueva al terminar. Si falló, se vuelve a abrir la que estaba.
if ($proceso.ExitCode -ne 0) {{ Start-Process -FilePath "{exe}" {argumentos} }}
schtasks /Delete /TN "{tarea}" /F 2>$null | Out-Null
"""


def instalar(archivo: Path) -> None:
    """Deja corriendo un PowerShell que espera a que se cierre la app, corre el instalador en
    silencio (Inno Setup reemplaza el programa y vuelve atrás solo si algo falla) y la abre de nuevo.

    La app instalada corre dentro de un "job" de Windows: un hijo común muere cuando ella se
    cierra, y la actualización no pasaba nunca. El PowerShell se lanza fuera del job (o, si el
    job no lo permite, con el Programador de tareas) y la app espera a que avise que arrancó.
    Si no avisa, no hay que cerrar la app: se levanta ErrorPortal con el camino del instalador."""
    if not puede_instalar():
        raise ErrorPortal(f"Esta copia no se instala sola. La versión quedó en {archivo}")
    if sys.platform == "darwin":
        _instalar_mac(archivo)
        return
    if archivo.suffix.lower() == ".zip":
        _instalar_zip(archivo)
        return
    if archivo.suffix.lower() != ".exe":
        raise ErrorPortal(f"El paquete no es un instalador: {archivo.name}")
    marca = uuid.uuid4().hex
    log = carpeta_datos() / "actualizacion.log"
    script = carpeta_descargas() / "instalar.ps1"
    script.write_text(
        SCRIPT.format(
            log=log,
            log_setup=carpeta_descargas() / "instalador.log",
            marca=marca,
            pid=os.getpid(),
            setup=archivo,
            exe=Path(sys.executable).resolve(),
            argumentos="" if getattr(sys, "frozen", False) else '-ArgumentList "-m", "papa_field"',
            tarea=TAREA,
        ),
        encoding="utf-8-sig",
    )
    comando = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script)]
    if not (_lanzar_fuera_del_job(comando) and _arranco(log, marca)):
        _lanzar_con_programador(comando)
        if not _arranco(log, marca):
            raise ErrorPortal(f"No se pudo empezar la instalación. Cerrá Papa Field y abrí el instalador: {archivo}")


def _instalar_zip(archivo: Path) -> None:
    """Windows desde la 0.9.3, sin instalador .exe (el Control inteligente de aplicaciones lo
    bloqueaba): se descomprime la versión nueva y su propio pythonw.exe, firmado, espera a que
    se cierre esta app, reemplaza la carpeta instalada y la abre (papa_field.instalar)."""
    import shutil
    import zipfile

    carpeta = carpeta_descargas() / "nueva"
    shutil.rmtree(carpeta, ignore_errors=True)
    try:
        with zipfile.ZipFile(archivo) as paquete:
            paquete.extractall(carpeta)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ErrorPortal(f"No se pudo abrir el paquete: {exc}") from exc
    pythonw = carpeta / "Papa Field" / "python" / "pythonw.exe"
    if not pythonw.is_file():
        raise ErrorPortal(f"El paquete no trae la app: {archivo.name}")
    marca = uuid.uuid4().hex
    log = carpeta_datos() / "actualizacion.log"
    comando = [str(pythonw), "-m", "papa_field.instalar", "--esperar", str(os.getpid()), "--marca", marca]
    if not (_lanzar_fuera_del_job(comando) and _arranco(log, marca)):
        _lanzar_con_programador(comando)
        if not _arranco(log, marca):
            raise ErrorPortal(f"No se pudo empezar la instalación. La versión quedó en {carpeta}")


def _lanzar_fuera_del_job(comando: list[str]) -> bool:
    banderas = (
        subprocess.DETACHED_PROCESS
        | subprocess.CREATE_NEW_PROCESS_GROUP
        | subprocess.CREATE_NO_WINDOW
        | subprocess.CREATE_BREAKAWAY_FROM_JOB
    )
    try:
        proceso = subprocess.Popen(comando, creationflags=banderas, close_fds=True)
    except OSError:
        return False  # el job no deja que los hijos salgan
    if _en_job(proceso):
        proceso.kill()
        return False
    return True


def _en_job(proceso: subprocess.Popen) -> bool:
    import ctypes

    resultado = ctypes.c_int(0)
    manija = ctypes.c_void_p(int(proceso._handle))  # noqa: SLF001
    if not ctypes.windll.kernel32.IsProcessInJob(manija, None, ctypes.byref(resultado)):
        return True  # sin poder saberlo, mejor ir por el Programador de tareas
    return bool(resultado.value)


def _lanzar_con_programador(comando: list[str]) -> None:
    """El Programador de tareas corre el PowerShell aparte, sin relación con este proceso."""
    accion = subprocess.list2cmdline(comando)
    sin_ventana = subprocess.CREATE_NO_WINDOW
    for orden in (
        ["schtasks", "/Create", "/TN", TAREA, "/TR", accion, "/SC", "ONCE", "/ST", "00:00", "/F"],
        ["schtasks", "/Run", "/TN", TAREA],
    ):
        subprocess.run(orden, capture_output=True, timeout=30, creationflags=sin_ventana)


def _arranco(log: Path, marca: str, limite: float = 15.0) -> bool:
    import time

    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        try:
            if marca in log.read_text(encoding="utf-8-sig", errors="replace"):
                return True
        except OSError:
            pass
        time.sleep(0.2)
    return False


# --- errores -------------------------------------------------------------------------------


def _limpiar_rutas(texto: str) -> str:
    """Las rutas de cada equipo (con el nombre de usuario de Windows) no viajan."""
    reemplazos = []
    for ruta, nombre in (
        (getattr(sys, "_MEIPASS", ""), "<app>"),
        (str(Path(sys.executable).resolve().parent) if getattr(sys, "frozen", False) else "", "<app>"),
        (str(raiz_instalada() or ""), "<app>"),
        (str(Path(papa_field.__file__).resolve().parents[2]), "<repo>"),
        (str(Path.home()), "~"),
    ):
        if ruta:
            # Tal cual, con barras normales y como sale en un repr ('C:\\Users\\ana').
            reemplazos += [(ruta.replace("\\", "\\\\"), nombre), (ruta, nombre), (ruta.replace("\\", "/"), nombre)]
    for ruta, nombre in reemplazos:
        texto = texto.replace(ruta, nombre)
    return texto


def anotar_error(tipo: str, mensaje: str, traza: str, contexto: str = "") -> None:
    error = {
        "tipo": tipo[:120],
        "mensaje": _limpiar_rutas(mensaje)[:2000],
        "traza": _limpiar_rutas(traza)[:20000],
        "contexto": _limpiar_rutas(contexto)[:2000],
        "version": papa_field.__version__,
        "ocurrido": datetime.now(timezone.utc).isoformat(),
    }
    ruta = carpeta_datos() / PENDIENTES
    with _CANDADO:
        lineas = _pendientes_crudos(ruta)
        clave = (error["tipo"], error["mensaje"], error["traza"])
        if any((e.get("tipo"), e.get("mensaje"), e.get("traza")) == clave for e in lineas[-20:]):
            return  # el mismo error repetido en seguida (un bucle) se manda una vez
        lineas = (lineas + [error])[-MAX_PENDIENTES:]
        ruta.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lineas), encoding="utf-8")


def anotar_cosido(informe: dict) -> None:
    """El informe de un cosido que terminó (resumen de etapas, alertas y, si falló, el final del
    registro) queda para mandar al portal con los errores. Sin rutas, nombres de proyectos ni fotos."""
    informe = dict(informe, version=papa_field.__version__, ocurrido=datetime.now(timezone.utc).isoformat())
    for campo in ("mensaje", "cola"):
        informe[campo] = _limpiar_rutas(str(informe.get(campo) or ""))[:20000]
    ruta = carpeta_datos() / COSIDOS
    with _CANDADO:
        lineas = (_pendientes_crudos(ruta) + [informe])[-MAX_COSIDOS:]
        ruta.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lineas), encoding="utf-8")


def _pendientes_crudos(ruta: Path) -> list[dict]:
    try:
        texto = ruta.read_text(encoding="utf-8")
    except OSError:
        return []
    salida = []
    for linea in texto.splitlines():
        try:
            salida.append(json.loads(linea))
        except ValueError:
            continue
    return salida


def pendientes() -> list[dict]:
    return _pendientes_crudos(carpeta_datos() / PENDIENTES)


def enviar_errores() -> int:
    """Manda los errores anotados. Si no hay conexión, quedan para la próxima."""
    return _enviar_pendientes(PENDIENTES, "/api/v1/errores", "errores", 50)


def enviar_cosidos() -> int:
    """Manda los informes de cosido anotados. Si no hay conexión, quedan para la próxima."""
    return _enviar_pendientes(COSIDOS, "/api/v1/cosidos", "cosidos", 10)


def enviar_todo() -> int:
    """Errores e informes de cosido. Al abrir la app, al buscar una actualización y cada tanto
    mientras está abierta (antes solo al abrir: con la app abierta días, no llegaba nada)."""
    return enviar_errores() + enviar_cosidos()


def _enviar_pendientes(archivo: str, ruta_api: str, clave: str, por_envio: int) -> int:
    ruta = carpeta_datos() / archivo
    with _CANDADO:
        lote = _pendientes_crudos(ruta)
    enviados = 0
    while lote:
        tanda, lote = lote[:por_envio], lote[por_envio:]
        _pedir("POST", ruta_api, json={clave: tanda})
        enviados += len(tanda)
        with _CANDADO:
            # Los anotados mientras se mandaba quedan.
            ruta.write_text(
                "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in _pendientes_crudos(ruta)[len(tanda):]),
                encoding="utf-8",
            )
    return enviados


_CANDADO = threading.Lock()


class _Anotador(logging.Handler):
    """Todo error registrado con su traza (logging.exception) queda para mandar al portal:
    los de la ventana, los de las tareas de la app y los de los cálculos de la web."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)

    def emit(self, record: logging.LogRecord) -> None:
        if not record.exc_info or not record.exc_info[0]:
            return
        tipo, valor, rastro = record.exc_info
        try:
            anotar_error(
                tipo.__name__,
                str(valor),
                "".join(traceback.format_exception(tipo, valor, rastro)),
                record.getMessage(),
            )
        except Exception:  # noqa: BLE001 - anotar un error nunca rompe la app
            pass


def instalar_anotador() -> None:
    raiz = logging.getLogger()
    if not any(isinstance(handler, _Anotador) for handler in raiz.handlers):
        raiz.addHandler(_Anotador())

    def sin_atrapar(tipo, valor, rastro):
        logging.error("Error sin atrapar", exc_info=(tipo, valor, rastro))
        sys.__excepthook__(tipo, valor, rastro)

    def en_hilo(args):
        if args.exc_type is not SystemExit:
            logging.error("Error en el hilo %s", args.thread.name if args.thread else "?", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = sin_atrapar
    threading.excepthook = en_hilo

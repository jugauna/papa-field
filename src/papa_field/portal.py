"""Conexión con el portal de Papa Field (papa-portal): actualizaciones y aviso de errores.

La app funciona sin internet. Solo se conecta para buscar una versión nueva y para mandar los
errores inesperados que quedaron anotados (nada de proyectos ni datos de campo).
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
from papa_field.rutas import carpeta_datos

PORTAL_URL = "https://papafield.jugauna.com"
ARCHIVO = "instalacion.json"
PENDIENTES = "errores-pendientes.jsonl"
MAX_PENDIENTES = 200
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
    return datos


def buscar_actualizacion(commit_web: str = "") -> dict:
    """{'hay_nueva', 'ultima': {...} | None}. Además deja en el portal la versión de este equipo."""
    return _pedir("POST", "/api/v1/estado", json=datos_equipo(commit_web)).json()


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
    """Solo la app instalada (.exe) se reemplaza sola. La copia de desarrollo se actualiza con git."""
    return getattr(sys, "frozen", False) and sys.platform == "win32"


SCRIPT = r"""
$ErrorActionPreference = "Stop"
$log = "{log}"
function Anotar($texto) {{ Add-Content -Path $log -Value "$(Get-Date -Format s) $texto" -Encoding utf8 }}
$destino = "{destino}"
$nueva = "$destino.nueva"
$anterior = "$destino.anterior"
try {{
    Wait-Process -Id {pid} -Timeout 120 -ErrorAction SilentlyContinue
    Anotar "Instalando {archivo}"
    if (Test-Path $nueva) {{ Remove-Item -Recurse -Force $nueva }}
    Expand-Archive -Path "{archivo}" -DestinationPath $nueva -Force
    if (-not (Test-Path "$nueva\{exe}")) {{ throw "El paquete no trae {exe}" }}
    if (Test-Path $anterior) {{ Remove-Item -Recurse -Force $anterior }}
    for ($i = 0; $i -lt 20; $i++) {{
        try {{ Rename-Item -Path $destino -NewName (Split-Path $anterior -Leaf); break }}
        catch {{ Start-Sleep -Milliseconds 500 }}
    }}
    if (Test-Path $destino) {{ throw "La versión anterior sigue en uso" }}
    Rename-Item -Path $nueva -NewName (Split-Path $destino -Leaf)
    Anotar "Listo"
    Start-Process -FilePath "$destino\{exe}"
    Remove-Item -Recurse -Force $anterior -ErrorAction SilentlyContinue
}} catch {{
    Anotar "Falló: $_"
    if (-not (Test-Path $destino) -and (Test-Path $anterior)) {{
        Rename-Item -Path $anterior -NewName (Split-Path $destino -Leaf)
    }}
    Start-Process -FilePath "$destino\{exe}"
}}
"""


def instalar(archivo: Path) -> None:
    """Deja corriendo un PowerShell que espera a que se cierre la app, cambia la carpeta del
    programa por la nueva (con vuelta atrás si algo falla) y la vuelve a abrir.
    Quien llama tiene que cerrar la app enseguida."""
    if not puede_instalar():
        raise ErrorPortal(f"Esta copia no se instala sola. La versión quedó en {archivo}")
    destino = Path(sys.executable).resolve().parent
    script = carpeta_descargas() / "instalar.ps1"
    script.write_text(
        SCRIPT.format(
            log=carpeta_datos() / "actualizacion.log",
            destino=destino,
            pid=os.getpid(),
            archivo=archivo,
            exe=Path(sys.executable).name,
        ),
        encoding="utf-8-sig",
    )
    banderas = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script)],
        creationflags=banderas,
        close_fds=True,
    )


# --- errores -------------------------------------------------------------------------------


def _limpiar_rutas(texto: str) -> str:
    """Las rutas de cada equipo (con el nombre de usuario de Windows) no viajan."""
    reemplazos = []
    for ruta, nombre in (
        (getattr(sys, "_MEIPASS", ""), "<app>"),
        (str(Path(sys.executable).resolve().parent) if getattr(sys, "frozen", False) else "", "<app>"),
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
    ruta = carpeta_datos() / PENDIENTES
    with _CANDADO:
        lote = _pendientes_crudos(ruta)
    enviados = 0
    while lote:
        tanda, lote = lote[:50], lote[50:]
        _pedir("POST", "/api/v1/errores", json={"errores": tanda})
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

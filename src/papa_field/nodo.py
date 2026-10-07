"""Surco para la web: un servidor que habla como NodeODM y cose con Surco.

La web (papa-analytics, services/odm.py) le manda el cosido a un NodeODM en la LAN. Este
servidor contesta las mismas rutas que la web usa (/info, /options, /task/new/init,
/task/new/upload, /task/new/commit, /task/{uuid}/info, /task/{uuid}/output, /task/cancel,
/task/{uuid}/download/all.zip) y por dentro corre Surco en un proceso aparte, como la desktop.
Así la web cose con Surco sin cambiar la dirección del motor (NODEODM_URL).

    pythonw -m papa_field.nodo [--puerto 3001]

Las tareas quedan en <carpeta de datos>/nodo/<uuid>: fotos, el trabajo de Surco y el all.zip.
Se cose de a una (como NodeODM con maxParallelTasks=1); las demás esperan en cola.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from papa_field import licencia, surco
from papa_field.rutas import carpeta_datos

PUERTO = 3001
# Lo que devuelve NodeODM en status.code (services/odm.py: ODM_STATUSES de la web).
EN_COLA, CORRIENDO, FALLO, COMPLETA, CANCELADA = 10, 20, 30, 40, 50
MS_RE = re.compile(r"_MS_(G|R|RE|NIR)\.tiff?$", re.IGNORECASE)
IMAGENES = {".jpg", ".jpeg", ".tif", ".tiff", ".png"}
# Las opciones de los presets de la web: se aceptan y se devuelven en /info (assert_preset_applied).
OPCIONES = (
    ("fast-orthophoto", "bool", "false"),
    ("dsm", "bool", "false"),
    ("resize-to", "int", "2048"),
    ("feature-quality", "enum", "high"),
    ("pc-quality", "enum", "medium"),
    ("orthophoto-resolution", "float", "5"),
    ("max-concurrency", "int", "4"),
    ("matcher-neighbors", "int", "0"),
    ("skip-3dmodel", "bool", "false"),
    ("skip-report", "bool", "false"),
    ("optimize-disk-space", "bool", "false"),
    ("radiometric-calibration", "enum", "none"),
    ("auto-boundary", "bool", "false"),
)
# Tareas viejas que se borran solas (NodeODM también limpia: --cleanup_tasks_after).
DIAS_GUARDADAS = 3

log = logging.getLogger("papa_field.nodo")


def carpeta() -> Path:
    base = carpeta_datos() / "nodo"
    base.mkdir(parents=True, exist_ok=True)
    return base


class Tareas:
    """Las tareas en disco (sobreviven a un reinicio) y la cola de a una."""

    def __init__(self, raiz: Path) -> None:
        self.raiz = raiz
        self.candado = threading.RLock()
        self.despertar = threading.Event()

    # --- datos de cada tarea -------------------------------------------------------------

    def ruta(self, tarea: str) -> Path:
        if not re.fullmatch(r"[0-9a-f-]{36}", tarea):
            raise KeyError(tarea)
        return self.raiz / tarea

    def leer(self, tarea: str) -> dict:
        try:
            return json.loads((self.ruta(tarea) / "tarea.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise KeyError(tarea) from exc

    def guardar(self, datos: dict) -> None:
        ruta = self.ruta(datos["uuid"]) / "tarea.json"
        temporal = ruta.with_suffix(".tmp")
        temporal.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
        temporal.replace(ruta)

    def todas(self) -> list[dict]:
        salida = []
        for ruta in self.raiz.glob("*/tarea.json"):
            try:
                salida.append(json.loads(ruta.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(salida, key=lambda d: d.get("creada", 0))

    # --- ciclo de vida -------------------------------------------------------------------

    def crear(self, nombre: str, opciones: list[dict]) -> str:
        tarea = str(uuid.uuid4())
        (self.raiz / tarea / "fotos").mkdir(parents=True)
        self.guardar({
            "uuid": tarea, "nombre": nombre, "opciones": opciones, "creada": time.time(),
            "codigo": EN_COLA, "mensaje": "", "subida": False,
        })
        return tarea

    def subir(self, tarea: str, nombre: str, contenido) -> None:
        datos = self.leer(tarea)
        if datos.get("subida"):
            raise ValueError("La tarea ya se cerró: no admite más fotos")
        nombre = Path(nombre).name
        if Path(nombre).suffix.lower() not in IMAGENES:
            return
        with (self.ruta(tarea) / "fotos" / nombre).open("wb") as salida:
            shutil.copyfileobj(contenido, salida, 1024 * 1024)

    def cerrar(self, tarea: str) -> None:
        with self.candado:
            datos = self.leer(tarea)
            datos["subida"] = True
            datos["encolada"] = time.time()
            self.guardar(datos)
        self.despertar.set()

    def cancelar(self, tarea: str) -> None:
        with self.candado:
            datos = self.leer(tarea)
            if datos["codigo"] in (COMPLETA, FALLO, CANCELADA):
                return
            if datos["codigo"] == CORRIENDO:
                surco.cancelar(self.ruta(tarea) / "surco")
            datos.update(codigo=CANCELADA, mensaje="Cancelado", terminada=time.time())
            self.guardar(datos)

    def info(self, tarea: str) -> dict:
        """Como /task/{uuid}/info de NodeODM, con el avance que deja Surco."""
        with self.candado:
            datos = self.leer(tarea)
        fotos = self.fotos(tarea)
        progreso = 100.0 if datos["codigo"] == COMPLETA else 0.0
        texto = datos.get("mensaje", "")
        if datos["codigo"] == CORRIENDO:
            consulta = surco.consultar(self.ruta(tarea) / "surco")
            # La ingesta de la web va de 95 a 100: el cosido ocupa hasta 94.
            progreso = round(min(94.0, float(consulta.get("porcentaje", 0)) * 0.94), 1)
            texto = f"Surco: {consulta.get('texto', '')}"
        inicio = datos.get("empezada") or datos["creada"]
        fin = datos.get("terminada") or time.time()
        estado: dict = {"code": datos["codigo"]}
        if datos["codigo"] == FALLO:
            estado["errorMessage"] = datos.get("mensaje", "")
        return {
            "uuid": tarea,
            "name": datos.get("nombre", ""),
            "dateCreated": int(datos["creada"] * 1000),
            "processingTime": int((fin - inicio) * 1000) if datos.get("empezada") else 0,
            "status": estado,
            "options": datos.get("opciones", []),
            "imagesCount": len(fotos),
            "progress": progreso,
            "output": texto,
        }

    def salida(self, tarea: str, desde: int = 0) -> list[str]:
        """Las líneas del registro (/task/{uuid}/output). El error de Surco va con [ERROR], que es
        lo que busca explain_failure de la web."""
        datos = self.leer(tarea)
        lineas = []
        registro = self.ruta(tarea) / "surco" / surco.REGISTRO
        if registro.is_file():
            lineas = registro.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]
        if datos["codigo"] == FALLO and datos.get("mensaje"):
            lineas.append(f"[ERROR] {datos['mensaje']}")
        return lineas[max(0, desde):]

    def fotos(self, tarea: str) -> list[str]:
        return sorted(p.name for p in (self.ruta(tarea) / "fotos").iterdir() if p.suffix.lower() in IMAGENES)

    # --- el cosido -----------------------------------------------------------------------

    def trabajar(self) -> None:
        """Hilo de fondo: corre las tareas cerradas de a una, en el orden en que llegaron."""
        self._recuperar()
        while True:
            try:
                self._limpiar()
                siguiente = next(
                    (d for d in self.todas() if d["codigo"] == EN_COLA and d.get("subida")), None
                )
                if siguiente is None:
                    self.despertar.wait(30)
                    self.despertar.clear()
                    continue
                self._coser(siguiente["uuid"])
            except Exception:  # noqa: BLE001 - el servidor sigue con la próxima tarea
                log.exception("Falló una tarea")
                time.sleep(5)

    def _recuperar(self) -> None:
        """Lo que estaba corriendo cuando se apagó la Yoga no va a terminar: queda fallido."""
        for datos in self.todas():
            if datos["codigo"] == CORRIENDO:
                datos.update(codigo=FALLO, mensaje="Se cortó: la computadora se apagó o se cerró Surco", terminada=time.time())
                self.guardar(datos)

    def _limpiar(self) -> None:
        limite = time.time() - DIAS_GUARDADAS * 86400
        for datos in self.todas():
            if datos["codigo"] in (COMPLETA, FALLO, CANCELADA) and (datos.get("terminada") or datos["creada"]) < limite:
                shutil.rmtree(self.ruta(datos["uuid"]), ignore_errors=True)

    def _coser(self, tarea: str) -> None:
        nombres = self.fotos(tarea)
        sensor = "ms" if any(MS_RE.search(n) for n in nombres) else "rgb"
        if sensor == "ms":
            nombres = [n for n in nombres if MS_RE.search(n)]
        datos = self.leer(tarea)
        preset = preset_surco(datos.get("opciones", []))
        trabajo = self.ruta(tarea) / "surco"
        with self.candado:
            datos = self.leer(tarea)
            if datos["codigo"] != EN_COLA:
                return
            surco.lanzar(trabajo, self.ruta(tarea) / "fotos", nombres, trabajo / "orto.tif", preset, sensor)
            datos.update(codigo=CORRIENDO, empezada=time.time(), sensor=sensor, preset=preset)
            self.guardar(datos)
        log.info("Tarea %s: %d fotos %s, preset %s", tarea, len(nombres), sensor, preset)
        while True:
            time.sleep(2)
            with self.candado:
                datos = self.leer(tarea)
                if datos["codigo"] == CANCELADA:
                    return
                consulta = surco.consultar(trabajo)
                if "fin" not in consulta:
                    continue
                fin = consulta["fin"]
            break
        codigo = int(fin.get("codigo", 2))
        if codigo == 0:
            try:
                self._empaquetar(tarea, trabajo)
            except Exception as exc:  # noqa: BLE001 - se le avisa a la web
                datos.update(codigo=FALLO, mensaje=f"Surco terminó pero no se pudo armar el resultado: {exc}"[:700])
            else:
                resumen = fin.get("resumen") or {}
                datos.update(codigo=COMPLETA, mensaje=f"Surco: listo a {resumen.get('resolucion_cm', '?')} cm", resumen=resumen)
        elif codigo == -2:
            datos.update(codigo=CANCELADA, mensaje="Cancelado")
        else:
            datos.update(codigo=FALLO, mensaje=(fin.get("mensaje") or f"Surco terminó con error {codigo}")[:700])
        datos["terminada"] = time.time()
        with self.candado:
            if self.leer(tarea)["codigo"] != CANCELADA:
                self.guardar(datos)

    def _empaquetar(self, tarea: str, trabajo: Path) -> None:
        """all.zip con los nombres de OpenDroneMap (extract_rasters_from_zip de la web). Sin
        comprimir: los GeoTIFF ya vienen comprimidos y así se arma en segundos."""
        zip_final = self.ruta(tarea) / "all.zip"
        temporal = zip_final.with_suffix(".tmp")
        with zipfile.ZipFile(temporal, "w", zipfile.ZIP_STORED, allowZip64=True) as archivo:
            archivo.write(trabajo / "orto.tif", "odm_orthophoto/odm_orthophoto.tif")
            if (trabajo / "dsm.tif").is_file():
                archivo.write(trabajo / "dsm.tif", "odm_dem/dsm.tif")
        temporal.replace(zip_final)
        # Lo intermedio (base de puntos, fotos) ocupa mucho y ya no hace falta.
        shutil.rmtree(trabajo / "trabajo", ignore_errors=True)
        shutil.rmtree(self.ruta(tarea) / "fotos", ignore_errors=True)
        (self.ruta(tarea) / "fotos").mkdir()


def preset_surco(opciones: list[dict]) -> str:
    """El preset "calidad" de la web es el único sin fast-orthophoto: ese va con el de Surco."""
    nombres = {str(o.get("name")): o.get("value") for o in opciones if isinstance(o, dict)}
    rapido = str(nombres.get("fast-orthophoto", "")).lower() in ("true", "1")
    return "rapido" if rapido or not nombres else "calidad"


def crear_app(tareas: Tareas):
    import papa_field

    app = FastAPI(title="Surco (NodeODM)")

    def existe(tarea: str) -> None:
        try:
            tareas.leer(tarea)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Tarea no encontrada") from exc

    @app.get("/info")
    def info():
        cola = sum(1 for d in tareas.todas() if d["codigo"] in (EN_COLA, CORRIENDO) and d.get("subida"))
        return {
            "version": "2.2.4", "engine": "surco", "engineVersion": papa_field.__version__,
            "taskQueueCount": cola, "maxImages": None, "maxParallelTasks": 1, "cpuCores": os.cpu_count() or 1,
        }

    @app.get("/options")
    def options():
        return [{"name": n, "type": t, "value": v, "domain": "", "help": "Surco"} for n, t, v in OPCIONES]

    @app.post("/task/new/init")
    def init(name: str = Form(""), options: str = Form("[]")):
        try:
            licencia.exigir_escritura()
        except licencia.SoloLectura as exc:
            return JSONResponse({"error": str(exc)})
        try:
            opciones = json.loads(options or "[]")
        except ValueError:
            return JSONResponse({"error": "options no es JSON"})
        return {"uuid": tareas.crear(name, opciones if isinstance(opciones, list) else [])}

    @app.post("/task/new/upload/{tarea}")
    async def upload(tarea: str, images: list[UploadFile] = File(...)):
        existe(tarea)
        try:
            for archivo in images:
                tareas.subir(tarea, archivo.filename or "foto.jpg", archivo.file)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)})
        return {"success": True}

    @app.post("/task/new/commit/{tarea}")
    def commit(tarea: str):
        existe(tarea)
        tareas.cerrar(tarea)
        return {"uuid": tarea}

    @app.get("/task/{tarea}/info")
    def task_info(tarea: str):
        existe(tarea)
        return tareas.info(tarea)

    @app.get("/task/{tarea}/output")
    def output(tarea: str, line: int = 0):
        existe(tarea)
        return tareas.salida(tarea, line)

    @app.post("/task/cancel")
    async def cancel(request: Request):
        formulario = await request.form()
        tarea = str(formulario.get("uuid") or "")
        existe(tarea)
        tareas.cancelar(tarea)
        return {"success": True}

    @app.post("/task/remove")
    async def remove(request: Request):
        formulario = await request.form()
        tarea = str(formulario.get("uuid") or "")
        existe(tarea)
        tareas.cancelar(tarea)
        shutil.rmtree(tareas.ruta(tarea), ignore_errors=True)
        return {"success": True}

    @app.get("/task/{tarea}/download/{asset}")
    def download(tarea: str, asset: str):
        existe(tarea)
        if asset != "all.zip":
            raise HTTPException(status_code=404, detail="Solo all.zip")
        archivo = tareas.ruta(tarea) / "all.zip"
        if not archivo.is_file():
            raise HTTPException(status_code=404, detail="La tarea todavía no terminó")
        return FileResponse(archivo, media_type="application/zip", filename="all.zip")

    return app


# --- control desde la app (Configuración → Cosido para la web) -------------------------------

ACCESO = "Papa Field - Surco para la web.lnk"


def contesta(timeout: float = 1.5) -> str:
    """Qué motor contesta en el puerto: "surco", "odm" (NodeODM en Docker) o "" si nada."""
    import httpx

    try:
        return str(httpx.get(f"http://127.0.0.1:{PUERTO}/info", timeout=timeout).json().get("engine") or "?")
    except Exception:  # noqa: BLE001 - apagado o el puerto lo usa otra cosa
        return ""


def _comando() -> tuple[list[str], Path]:
    """pythonw -m papa_field.nodo, con la carpeta desde donde se encuentra el código: la de la app
    instalada (python311._pth ya incluye src) o src/ en la copia de desarrollo (-m la agrega)."""
    import sys

    from papa_field.rutas import raiz_instalada

    python = Path(sys.executable)
    if python.name.lower() == "python.exe" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    raiz = raiz_instalada()
    return [str(python), "-m", "papa_field.nodo"], raiz or Path(__file__).resolve().parents[1]


def encender() -> None:
    import subprocess

    motor = contesta()
    if motor == "surco":
        return
    if motor:
        raise RuntimeError(
            "El puerto 3001 lo usa otro motor (NodeODM en Docker). Apagalo con: "
            "docker compose --profile odm stop nodeodm"
        )
    comando, carpeta_codigo = _comando()
    banderas = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(comando, cwd=carpeta_codigo, close_fds=True,  # noqa: S603
                         creationflags=banderas | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    except OSError:
        subprocess.Popen(comando, cwd=carpeta_codigo, close_fds=True, creationflags=banderas)  # noqa: S603


def apagar() -> None:
    import subprocess

    try:
        pid = int((carpeta() / "nodo.pid").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    (carpeta() / "nodo.pid").unlink(missing_ok=True)


REGLA = "Papa Field - Surco para la web"


def _python_servicio() -> str:
    return _comando()[0][0]


def firewall_permite() -> bool:
    """Hay una regla que deja entrar al puerto 3001 y ninguna que bloquee al Python del servicio
    (en Windows, una regla de bloqueo gana siempre). Se consulta sin ser administrador."""
    import subprocess

    script = (
        "$p = $env:PF_PYTHON; "
        "$f = Get-NetFirewallApplicationFilter | Where-Object { $_.Program -eq $p } | Get-NetFirewallRule; "
        "$bloquea = @($f | Where-Object { $_.Action -eq 'Block' -and $_.Enabled -eq 'True' }).Count; "
        "$permite = @(Get-NetFirewallRule -DisplayName $env:PF_REGLA -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -eq 'True' }).Count; "
        "if ($bloquea -eq 0 -and $permite -gt 0) { 'si' } else { 'no' }"
    )
    entorno = dict(os.environ, PF_PYTHON=_python_servicio(), PF_REGLA=REGLA)
    resultado = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], env=entorno, capture_output=True, text=True,
        check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return resultado.stdout.strip() == "si"


def permitir_en_firewall() -> None:
    """Pide permiso de administrador (UAC) una vez: borra las reglas que bloquean al Python del
    servicio (Windows las crea si se contesta "no" o si la red es pública) y deja entrar al puerto
    3001 solo desde la red local. La ruta del Python no cambia al actualizar la app."""
    import subprocess

    def comillas(texto: str) -> str:
        return "'" + texto.replace("'", "''") + "'"

    python, regla = comillas(_python_servicio()), comillas(REGLA)
    script = carpeta() / "permitir-firewall.ps1"
    script.write_text(
        "\n".join([
            f"Get-NetFirewallApplicationFilter | Where-Object {{ $_.Program -eq {python} }} | Get-NetFirewallRule |",
            "    Where-Object { $_.Action -eq 'Block' } | Remove-NetFirewallRule",
            f"Remove-NetFirewallRule -DisplayName {regla} -ErrorAction SilentlyContinue",
            f"New-NetFirewallRule -DisplayName {regla} -Direction Inbound -Action Allow -Protocol TCP -LocalPort {PUERTO} "
            f"-Program {python} -RemoteAddress LocalSubnet -Profile Any | Out-Null",
            "",
        ]),
        encoding="utf-8-sig",
    )
    elevar = (
        "Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
        "-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File',('\"' + $env:PF_SCRIPT + '\"')"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", elevar], env=dict(os.environ, PF_SCRIPT=str(script)),
                   capture_output=True, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not firewall_permite():
        raise RuntimeError("No se pudo permitir Surco en el firewall de Windows (¿se canceló el permiso?)")


def _carpeta_inicio() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def arranca_con_windows() -> bool:
    return (_carpeta_inicio() / ACCESO).is_file()


def arrancar_con_windows(activo: bool) -> None:
    """Un acceso directo en la carpeta Inicio del usuario (no pide administrador)."""
    import subprocess

    acceso = _carpeta_inicio() / ACCESO
    if not activo:
        acceso.unlink(missing_ok=True)
        return
    comando, carpeta_codigo = _comando()
    script = (
        "$a = (New-Object -ComObject WScript.Shell).CreateShortcut($env:PF_ACCESO); "
        "$a.TargetPath = $env:PF_PYTHON; $a.Arguments = '-m papa_field.nodo'; "
        "$a.WorkingDirectory = $env:PF_CARPETA; $a.Description = 'Surco para la web (Papa Analytics)'; $a.Save()"
    )
    entorno = dict(os.environ, PF_ACCESO=str(acceso), PF_PYTHON=comando[0], PF_CARPETA=str(carpeta_codigo))
    resultado = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=entorno, capture_output=True, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if resultado.returncode != 0 or not acceso.is_file():
        raise RuntimeError("No se pudo dejar Surco arrancando con Windows")


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Surco con la API de NodeODM, para la web")
    parser.add_argument("--puerto", type=int, default=PUERTO)
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - la web lo llama desde la LAN
    args = parser.parse_args()
    registro = carpeta() / "nodo.log"
    logging.basicConfig(filename=registro, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    (carpeta() / "nodo.pid").write_text(str(os.getpid()), encoding="utf-8")
    tareas = Tareas(carpeta())
    threading.Thread(target=tareas.trabajar, daemon=True, name="surco-cola").start()
    uvicorn.run(crear_app(tareas), host=args.host, port=args.puerto, log_config=None, access_log=False)


if __name__ == "__main__":
    main()

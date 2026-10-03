"""TiTiler local, la misma versión que el servidor (0.18.5), para las vistas previas del informe.

El backend arma la URL del archivo como en la web (`{backend_public_url}/files/projects/<id>/<archivo>`).
Acá, en lugar de bajarlo por HTTP, TiTiler lo lee del disco (path_dependency): mismo dibujo,
sin servir archivos ni pedir rangos.
"""


import socket
import threading
import time
from urllib.parse import unquote, urlparse

_URL = None
_BLOQUEO = threading.Lock()


def _puerto_libre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _app():
    from typing import Annotated

    from fastapi import FastAPI, Query
    from titiler.core.errors import DEFAULT_STATUS_CODES, add_exception_handlers
    from titiler.core.factory import TilerFactory

    from app.core.config import settings

    def ruta_local(url: Annotated[str, Query(description="URL o ruta del COG")]) -> str:
        partes = urlparse(url)
        piezas = [unquote(p) for p in partes.path.split("/") if p]
        if len(piezas) >= 4 and piezas[:2] == ["files", "projects"]:
            proyecto, archivo = piezas[2], piezas[3]
            if ".." not in (proyecto, archivo):
                return str(settings.projects_dir / proyecto / archivo)
        return url

    app = FastAPI(title="TiTiler local de Papa Field")
    cog = TilerFactory(router_prefix="/cog", path_dependency=ruta_local)
    app.include_router(cog.router, prefix="/cog")
    add_exception_handlers(app, DEFAULT_STATUS_CODES)
    return app


def asegurar() -> str:
    """Levanta el servidor una vez y deja settings apuntando a él. Devuelve la URL."""
    global _URL
    with _BLOQUEO:
        if _URL:
            return _URL
        import uvicorn

        from app.core.config import settings

        puerto = _puerto_libre()
        # log_config=None: en el .exe sin consola no hay stdout y el formato con colores de uvicorn
        # falla al arrancar. Sus mensajes van al registro de la app.
        servidor = uvicorn.Server(
            uvicorn.Config(_app(), host="127.0.0.1", port=puerto, log_level="warning", lifespan="off", log_config=None)
        )
        threading.Thread(target=servidor.run, name="titiler-local", daemon=True).start()
        limite = time.monotonic() + 20
        while not servidor.started and time.monotonic() < limite:
            time.sleep(0.05)
        if not servidor.started:
            raise RuntimeError("No arrancó el TiTiler local")
        _URL = f"http://127.0.0.1:{puerto}"
        settings.titiler_internal_url = _URL
        settings.backend_public_url = _URL
        return _URL

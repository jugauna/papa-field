"""Cliente del portal (papa-portal) contra un portal simulado: ingresar, buscar actualización,
bajar con verificación y mandar los errores anotados."""

import hashlib
import json
import logging
from pathlib import Path

import httpx
import pytest

from papa_field import portal

INSTALADOR = b"zip de la version nueva"


class Portal:
    """Responde como papa-portal /api/v1."""

    def __init__(self):
        self.token = "tok-1"
        self.recibidos: list[dict] = []
        self.cosidos: list[dict] = []
        self.equipo: dict = {}
        self.ultima = {
            "id": 7,
            "version": "9.0.0",
            "plataforma": "windows",
            "archivo": "PapaField-9.0.0-windows.zip",
            "tamano": len(INSTALADOR),
            "sha256": hashlib.sha256(INSTALADOR).hexdigest(),
            "notas": "Novedades",
            "url": "/api/v1/versiones/7/archivo",
        }

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        ruta = pedido.url.path
        if ruta == "/api/v1/vincular":
            datos = json.loads(pedido.content)
            if datos["password"] != "clave-segura":
                return httpx.Response(401, json={"detail": "Usuario o contraseña incorrectos"})
            self.equipo = datos
            return httpx.Response(200, json={"token": self.token, "usuario": datos["usuario"], "nombre": "Ana"})
        if pedido.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"detail": "Esta instalación tiene que volver a ingresar"})
        if ruta == "/api/v1/estado":
            self.equipo.update(json.loads(pedido.content))
            return httpx.Response(200, json={"hay_nueva": True, "ultima": self.ultima, "version_actual": self.equipo["version"]})
        if ruta == "/api/v1/versiones/7/archivo":
            return httpx.Response(200, content=INSTALADOR)
        if ruta == "/api/v1/errores":
            errores = json.loads(pedido.content)["errores"]
            self.recibidos += errores
            return httpx.Response(200, json={"guardados": len(errores)})
        if ruta == "/api/v1/cosidos":
            cosidos = json.loads(pedido.content)["cosidos"]
            self.cosidos += cosidos
            return httpx.Response(200, json={"guardados": len(cosidos)})
        return httpx.Response(404, json={"detail": "no"})


@pytest.fixture
def servidor(monkeypatch):
    simulado = Portal()
    monkeypatch.setattr(
        portal, "_cliente", lambda: httpx.Client(base_url="https://portal.test", transport=httpx.MockTransport(simulado))
    )
    return simulado


def test_ingresar_guarda_el_token_y_manda_el_equipo(servidor):
    with pytest.raises(portal.ErrorPortal, match="incorrectos"):
        portal.ingresar("ana", "mal")
    assert not portal.vinculada()
    datos = portal.ingresar("ana", "clave-segura", "6e09271")
    assert portal.vinculada() and datos["usuario"] == "ana"
    assert servidor.equipo["instalacion_id"] == datos["instalacion_id"]
    assert servidor.equipo["version"] == portal.papa_field.__version__ and servidor.equipo["commit_web"] == "6e09271"
    # El id de la instalación no cambia al volver a ingresar.
    assert portal.ingresar("ana", "clave-segura")["instalacion_id"] == datos["instalacion_id"]


def test_sin_ingresar_pide_usuario(servidor):
    with pytest.raises(portal.NecesitaIngresar):
        portal.buscar_actualizacion()


def test_buscar_y_bajar_con_verificacion(servidor):
    portal.ingresar("ana", "clave-segura")
    resultado = portal.buscar_actualizacion()
    assert resultado["hay_nueva"] and resultado["ultima"]["version"] == "9.0.0"
    avances = []
    archivo = portal.bajar(resultado["ultima"], lambda recibido, total: avances.append((recibido, total)))
    assert archivo.read_bytes() == INSTALADOR and avances[-1] == (len(INSTALADOR), len(INSTALADOR))
    # Un archivo que no coincide con el SHA-256 publicado no queda.
    malo = dict(resultado["ultima"], sha256="0" * 64, archivo="otro.zip")
    with pytest.raises(portal.ErrorPortal, match="no coincide"):
        portal.bajar(malo)
    assert not list(portal.carpeta_descargas().glob("otro.zip*"))
    # La copia de desarrollo no se reemplaza sola.
    with pytest.raises(portal.ErrorPortal, match="no se instala sola"):
        portal.instalar(archivo)


def test_token_revocado_vuelve_a_pedir_ingreso(servidor):
    portal.ingresar("ana", "clave-segura")
    servidor.token = "otro"
    with pytest.raises(portal.NecesitaIngresar):
        portal.buscar_actualizacion()
    assert not portal.vinculada()


def test_sin_conexion(monkeypatch):
    def caido(_pedido):
        raise httpx.ConnectError("sin red")

    monkeypatch.setattr(portal, "_cliente", lambda: httpx.Client(base_url="https://portal.test", transport=httpx.MockTransport(caido)))
    with pytest.raises(portal.ErrorPortal, match="No hay conexión"):
        portal.ingresar("ana", "clave-segura")


def test_errores_anotados_se_mandan_sin_rutas_del_equipo(servidor):
    portal.instalar_anotador()
    casa = str(Path.home())

    def fallar():
        try:
            open(Path.home() / "no-existe" / "archivo.tif")
        except OSError:
            logging.exception("Falló: Generando zonas VARI…")

    fallar()
    logging.error("Sin traza no se anota")
    fallar()  # el mismo error en seguida (un bucle) se anota una vez
    pendientes = portal.pendientes()
    assert len(pendientes) == 1
    error = pendientes[0]
    assert error["tipo"] == "FileNotFoundError" and error["contexto"] == "Falló: Generando zonas VARI…"
    texto = error["mensaje"] + error["traza"]
    assert casa not in texto and casa.replace("\\", "\\\\") not in texto and "~" in error["mensaje"]

    # Sin ingresar quedan guardados; al ingresar se mandan y se borran.
    with pytest.raises(portal.NecesitaIngresar):
        portal.enviar_errores()
    assert len(portal.pendientes()) == 1
    portal.ingresar("ana", "clave-segura")
    assert portal.enviar_errores() == 1
    assert servidor.recibidos[0]["tipo"] == "FileNotFoundError" and portal.pendientes() == []


def test_errores_e_informes_de_cosido_viajan_juntos_y_sin_rutas(servidor, monkeypatch):
    portal.ingresar("ana", "clave-segura")
    portal.anotar_error("ValueError", "falló", "traza")
    portal.anotar_cosido({"resultado": "fallo", "fotos": 12, "mensaje": f"no se leyó {Path.home()}/x.tif", "cola": f"en {Path.home()}"})
    assert portal.enviar_todo() == 2
    assert [e["tipo"] for e in servidor.recibidos] == ["ValueError"]
    (informe,) = servidor.cosidos
    assert informe["resultado"] == "fallo" and informe["version"] == portal.papa_field.__version__
    assert str(Path.home()) not in json.dumps(informe) and "~" in informe["mensaje"]
    assert portal.enviar_todo() == 0  # lo enviado no se repite

    # Sin conexión quedan anotados para la próxima.
    def sin_red(*_a, **_k):
        raise httpx.ConnectError("sin red")

    monkeypatch.setattr(portal, "_cliente", lambda: httpx.Client(base_url="https://portal.test", transport=httpx.MockTransport(sin_red)))
    portal.anotar_cosido({"resultado": "ok", "fotos": 3})
    with pytest.raises(portal.ErrorPortal):
        portal.enviar_todo()
    assert len(portal._pendientes_crudos(portal.carpeta_datos() / portal.COSIDOS)) == 1

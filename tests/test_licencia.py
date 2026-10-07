"""Licencia: 30 días de prueba desde la instalación, después solo lectura hasta que el portal
mande una licencia firmada para esta instalación."""

import base64
import json
from datetime import date, timedelta

import httpx
import pytest

from papa_field import api, ed25519, licencia, portal

SEMILLA = bytes(range(32))


@pytest.fixture(autouse=True)
def clave_de_prueba(monkeypatch):
    monkeypatch.setattr(licencia, "CLAVE_PORTAL", ed25519.clave_publica(SEMILLA))
    monkeypatch.setattr(licencia, "_sin_control", False)
    licencia.leer_licencia.cache_clear()


def _b64(dato: bytes) -> str:
    return base64.urlsafe_b64encode(dato).decode().rstrip("=")


def _firmar(contenido: dict, semilla: bytes = SEMILLA) -> str:
    """Como el portal (portal/licencias.py)."""
    mensaje = json.dumps(contenido, separators=(",", ":")).encode()
    return f"{_b64(mensaje)}.{_b64(ed25519.firmar(semilla, mensaje))}"


def _licencia(hasta: str | None = None, **cambios) -> str:
    contenido = {"instalacion": portal.leer()["instalacion_id"], "usuario": "ana", "hasta": hasta, "emitida": "2026-10-06"}
    return _firmar({**contenido, **cambios})


def _empezo_hace(dias: int) -> None:
    datos = licencia._leer()
    datos["desde"] = (date.today() - timedelta(days=dias)).isoformat()
    licencia._guardar(datos)


def test_la_prueba_dura_30_dias_desde_la_instalacion():
    estado = licencia.estado()
    assert (estado.tipo, estado.dias, estado.solo_lectura) == ("prueba", 30, False)
    assert estado.texto() == "Prueba: quedan 30 días"
    _empezo_hace(29)
    assert licencia.estado().texto() == "Prueba: queda 1 día"
    _empezo_hace(30)
    estado = licencia.estado()
    assert estado.tipo == "vencida" and estado.solo_lectura
    assert "solo lectura" in estado.detalle()


def test_vencida_se_puede_mirar_y_exportar_pero_no_editar(lote_con_vari):
    zona = api.crear_zona(lote_con_vari, name="LOTE", role="boundary", color="#ffffff", geojson={
        "type": "Polygon", "coordinates": [[[-57.64, -37.786], [-57.639, -37.786], [-57.639, -37.785], [-57.64, -37.786]]],
    })
    _empezo_hace(31)
    assert [p.id for p in api.proyectos()] == [lote_con_vari]
    assert api.proyecto(lote_con_vari).id == lote_con_vari
    assert api.exportar_zonas(lote_con_vari)["features"]
    for intento in (
        lambda: api.crear_proyecto("Otro"),
        lambda: api.actualizar_proyecto(lote_con_vari, name="Nuevo"),
        lambda: api.borrar_zona(lote_con_vari, zona.id),
        lambda: api.generar_indices(lote_con_vari, ["vari"]),
        lambda: api.crear_vuelo("Vuelo 1"),
    ):
        with pytest.raises(api.ErrorUsuario, match="solo lectura"):
            intento()
    assert api.zonas(lote_con_vari)[0].id == zona.id


def test_vencida_no_cose(lote_con_vari):
    from papa_field import cosido

    _empezo_hace(40)
    with pytest.raises(api.ErrorUsuario, match="solo lectura"):
        cosido.empezar(lote_con_vari, "vuelo", "rapido", "rgb")


def test_vencida_surco_no_acepta_tareas_de_la_web(tmp_path):
    from fastapi.testclient import TestClient

    from papa_field import nodo

    cliente = TestClient(nodo.crear_app(nodo.Tareas(tmp_path / "nodo")))
    (tmp_path / "nodo").mkdir()
    assert "uuid" in cliente.post("/task/new/init", data={"name": "a"}).json()
    _empezo_hace(30)
    assert "solo lectura" in cliente.post("/task/new/init", data={"name": "b"}).json()["error"]


def test_atrasar_el_reloj_no_alarga_la_prueba():
    hoy = date.today()
    assert licencia.estado(hoy).dias == 30
    assert licencia.estado(hoy + timedelta(days=10)).dias == 20
    assert licencia.estado(hoy).dias == 20


def test_la_licencia_del_portal_habilita_la_edicion():
    _empezo_hace(45)
    licencia.guardar_licencia(_licencia())
    estado = licencia.estado()
    assert (estado.tipo, estado.vence, estado.usuario, estado.solo_lectura) == ("licencia", None, "ana", False)
    assert estado.texto() == "" and "sin vencimiento" in estado.detalle()
    api.crear_proyecto("Con licencia")

    vence = date.today() + timedelta(days=5)
    licencia.guardar_licencia(_licencia(vence.isoformat()))
    assert licencia.estado().texto() == "Licencia: vence en 5 días"
    licencia.guardar_licencia(_licencia((date.today() - timedelta(days=1)).isoformat()))
    assert licencia.estado().solo_lectura

    # Si el portal ya no la manda (se la sacaron), vuelve a la prueba.
    licencia.guardar_licencia(_licencia())
    licencia.guardar_licencia(None)
    assert licencia.estado().solo_lectura


def test_no_vale_una_licencia_ajena_ni_una_firma_falsa():
    _empezo_hace(31)
    for token in (
        _licencia(instalacion="00000000-0000-0000-0000-000000000000"),
        _firmar({"instalacion": portal.leer()["instalacion_id"], "usuario": "x", "hasta": None}, semilla=bytes(32)),
        _licencia().replace(".", ".AA", 1),
        "basura",
    ):
        licencia.guardar_licencia(token)
        assert licencia.estado().solo_lectura, token
    # Editar el archivo a mano tampoco sirve.
    datos = licencia._leer()
    contenido = json.loads(licencia._b64(_licencia().split(".")[0]))
    datos["licencia"] = _b64(json.dumps({**contenido, "usuario": "otra"}).encode()) + "." + _licencia().split(".")[1]
    licencia._guardar(datos)
    assert licencia.estado().solo_lectura


def test_el_portal_manda_la_licencia_al_ingresar_y_al_buscar_actualizacion(monkeypatch):
    respuestas = {}

    def responder(pedido: httpx.Request) -> httpx.Response:
        if pedido.url.path == "/api/v1/vincular":
            return httpx.Response(200, json={"token": "t", "usuario": "ana", "nombre": "Ana", "licencia": respuestas["licencia"]})
        return httpx.Response(200, json={"hay_nueva": False, "ultima": None, "licencia": respuestas["licencia"]})

    monkeypatch.setattr(
        portal, "_cliente", lambda: httpx.Client(base_url="https://portal.test", transport=httpx.MockTransport(responder))
    )
    _empezo_hace(31)
    respuestas["licencia"] = _licencia()
    portal.ingresar("ana", "clave-segura")
    assert licencia.estado().tipo == "licencia"
    respuestas["licencia"] = None
    portal.buscar_actualizacion()
    assert licencia.estado().solo_lectura


def test_la_autoprueba_corre_con_la_prueba_vencida():
    _empezo_hace(31)
    licencia.sin_control()
    api.crear_proyecto("Autoprueba")

"""La ventana abre el último proyecto y arma todas las pantallas sin errores."""

import json
import os
import sys
import time
import tkinter as tk

import pytest

from papa_field import api, configuracion

# En la Mac sin pantalla de GitHub Actions, root.update() se queda trabado dentro de Tk (sin
# código nuestro en la pila). En una Mac de verdad la ventana se prueba abriendo la app.
pytestmark = pytest.mark.skipif(
    sys.platform == "darwin" and bool(os.environ.get("CI")), reason="Tk se traba en la Mac de CI"
)


@pytest.fixture(scope="module")
def _tk():
    # Una sola raíz por módulo: crear varias Tk seguidas en un proceso falla a veces en Windows
    # ("Can't find a usable init.tcl"). La app crea una sola.
    ventana = tk.Tk()
    ventana.withdraw()
    yield ventana
    ventana.destroy()


@pytest.fixture
def root(_tk):
    yield _tk
    for hijo in _tk.winfo_children():
        hijo.destroy()


def _esperar(root, condicion, limite=60.0):
    final = time.monotonic() + limite
    while time.monotonic() < final:
        root.update()
        if condicion():
            return
        time.sleep(0.05)
    raise AssertionError("La ventana no llegó al estado esperado")


def _abrir(root, project_id):
    from papa_field.app import Aplicacion

    configuracion.guardar(ultimo_proyecto_id=project_id)
    app = Aplicacion(root)
    _esperar(root, lambda: app.espacio is not None and app.espacio.project.layers and not app.ocupado.get())
    return app


def test_abre_el_ultimo_proyecto_y_todas_las_pestanas(root, lote_con_vari):
    app = _abrir(root, lote_con_vari)
    assert app.espacio.project.id == lote_con_vari
    for tab in ("visual", "anotaciones", "info", "cultivo", "reporte"):
        app.espacio.set_tab(tab)
        root.update()
    assert app.error.get() == ""


def test_prender_un_indice_lo_hace_el_activo(root, lote_con_vari):
    espacio = _abrir(root, lote_con_vari).espacio
    assert espacio.active_kind == "vari"
    espacio.set_visible("tgi", True)
    assert espacio.active_kind == "tgi"
    espacio.set_visible("tgi", False)
    assert espacio.active_kind == "vari"


def test_un_dibujo_se_guarda_como_lote(root, lote_con_vari, fixtures):
    app = _abrir(root, lote_con_vari)
    espacio = app.espacio
    geom = json.loads((fixtures / "lote.geojson").read_text(encoding="utf-8"))["geometry"]
    espacio._al_dibujar(geom, "polygon", None)
    assert espacio.tab == "anotaciones" and espacio.draft["name"] == "ÁREA"
    espacio.guardar_borrador("boundary")
    _esperar(root, lambda: any(z.role == "boundary" for z in espacio.zonas))
    lote = next(z for z in api.zonas(lote_con_vari) if z.role == "boundary")
    assert (lote.name, lote.color) == ("LOTE", "#ffffff")


def test_generar_zonas_sigue_la_tarea_de_la_web(root, lote_con_vari):
    app = _abrir(root, lote_con_vari)
    app.espacio.generar_zonas()
    assert app.ocupado.get().startswith("Generando zonas VARI")
    _esperar(root, lambda: not app.ocupado.get() and len(app.espacio.zonas) == 4)
    assert app.espacio.tab == "anotaciones" and app.error.get() == ""


def test_lote_y_zonas_se_apagan_por_grupo(root, lote_con_vari):
    app = _abrir(root, lote_con_vari)
    app.espacio.generar_zonas()
    _esperar(root, lambda: not app.ocupado.get() and len(app.espacio.zonas) == 4)
    espacio = app.espacio
    roles = lambda: {z["role"] for z in espacio.visor.zonas}  # noqa: E731
    assert roles() == {"vari_class"}
    espacio.seleccion = None
    espacio.alternar_vector("vari_class")
    assert roles() == set()
    assert app.config.get("capas_ocultas") == ["vari_class"]
    espacio.alternar_vector("vari_class")
    assert "vari_class" in roles() and app.config.get("capas_ocultas") == []


def test_casillas_de_lote_y_zonas_muestran_lo_que_se_ve(root, lote_con_vari):
    import gc
    import tkinter as tk

    app = _abrir(root, lote_con_vari)
    app.espacio.generar_zonas()
    _esperar(root, lambda: not app.ocupado.get() and len(app.espacio.zonas) == 4)
    gc.collect()  # antes, las variables de estas casillas se perdían y se veían destildadas
    root.update()

    def casillas(widget):
        for hijo in widget.winfo_children():
            if isinstance(hijo, tk.Checkbutton):
                yield hijo
            yield from casillas(hijo)

    valores = []
    for casilla in casillas(app.espacio.izquierda):
        try:
            valores.append(bool(root.getvar(str(casilla.cget("variable")))))
        except tk.TclError:
            valores.append(False)
    # Ortomosaico, VARI y TGI prendidos o no, pero "Zonas" está visible y su casilla tildada.
    assert app.config.get("capas_ocultas") == []
    assert valores[-2] is True  # Zonas (la última es "Mapa base satelital")


def test_fecha_del_vuelo_desde_info(root, lote_con_vari):
    app = _abrir(root, lote_con_vari)
    app.espacio.guardar_fecha_vuelo("2026-09-18 11:02")
    _esperar(root, lambda: app.espacio.project.flight_started_at is not None)
    assert app.espacio.project.flight_started_at.hour == 14  # 11:02 de Argentina en UTC


def test_proyectos_y_deposito(root, fixtures):
    from papa_field.app import Aplicacion

    api.crear_proyecto("Uno")
    app = Aplicacion(root)
    app.ver_deposito()  # sin carpetas
    root.update()
    vuelo = api.crear_vuelo("2026-09-28 Lote Norte")["name"]
    api.subir_archivo(vuelo, fixtures / "vuelo" / "DJI_20260918110250_0001_D.JPG")
    app.ver_deposito()
    root.update()
    assert app.vuelo_elegido == vuelo == "2026-09-28-Lote-Norte"
    app.ver_proyectos()
    root.update()
    assert app.espacio is None and app.error.get() == ""

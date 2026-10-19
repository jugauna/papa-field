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


class _Evento:
    def __init__(self, x, y):
        self.x, self.y = x, y


def test_elegir_zona_en_el_mapa_y_mover_y_sumar_vertices(root, lote_con_vari):
    """Como MapCanvas.tsx: clic con "Mover" elige la zona; sus vértices se arrastran y un clic en
    el medio de un lado suma uno. La geometría se guarda con PATCH."""
    import rasterio
    from rasterio.warp import transform_bounds

    from app.core.config import settings

    with rasterio.open(settings.projects_dir / lote_con_vari / "orthomosaic_cog.tif") as orto:
        oeste, sur, este, norte = transform_bounds(orto.crs, "EPSG:4326", *orto.bounds)
    dx, dy = (este - oeste) / 4, (norte - sur) / 4
    cuadrado = [[oeste + dx, sur + dy], [este - dx, sur + dy], [este - dx, norte - dy], [oeste + dx, norte - dy]]
    zona = api.crear_zona(lote_con_vari, geojson={"type": "Polygon", "coordinates": [cuadrado + [cuadrado[0]]]})
    espacio = _abrir(root, lote_con_vari).espacio
    visor = espacio.visor
    _esperar(root, lambda: any(z["id"] == zona.id for z in visor.zonas))

    def clic(x, y, hasta=None):
        visor._pulsar(_Evento(x, y))
        if hasta:
            visor._mover(_Evento(*hasta))
        visor._soltar(_Evento(*(hasta or (x, y))))
        root.update()

    centro = visor.lonlat_a_pantalla((oeste + este) / 2, (sur + norte) / 2)
    clic(*centro)
    assert espacio.seleccion == zona.id
    # Arrastrar el primer vértice 30 píxeles a la izquierda.
    x0, y0 = visor.lonlat_a_pantalla(*cuadrado[0])
    clic(x0, y0, hasta=(x0 - 30, y0))
    _esperar(root, lambda: not espacio.app.ocupado.get())
    movida = next(z for z in api.zonas(lote_con_vari) if z.id == zona.id)
    assert movida.geojson["coordinates"][0][0][0] < cuadrado[0][0]
    # Clic en el medio del lado de abajo: un vértice más.
    _esperar(root, lambda: visor._anillo_editable() and visor._anillo_editable()[0][0] < cuadrado[0][0])
    a, b = visor._anillo_editable()[0], visor._anillo_editable()[1]
    clic(*visor.lonlat_a_pantalla((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
    _esperar(root, lambda: len(next(z for z in api.zonas(lote_con_vari) if z.id == zona.id).geojson["coordinates"][0]) == 6)
    # Clic fuera de toda zona: ninguna elegida.
    clic(3, 3)
    assert espacio.seleccion is None
    assert espacio.app.error.get() == ""


def test_exportar_ortomosaico_desde_la_ventana(root, lote_con_vari, tmp_path, monkeypatch):
    """El botón abre el diálogo con las capas del proyecto y guarda el GeoTIFF elegido."""
    from tkinter import filedialog, ttk

    app = _abrir(root, lote_con_vari)
    destino = tmp_path / "ortomosaico.tif"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **_k: str(destino))
    app.espacio.dialogo_exportar()
    root.update()
    ventana = next(h for h in root.winfo_children() if isinstance(h, tk.Toplevel))

    def buscar(w):
        for h in w.winfo_children():
            yield h
            yield from buscar(h)

    combo = next(w for w in buscar(ventana) if isinstance(w, ttk.Combobox))
    assert combo.cget("values")[0] == "Ortomosaico"
    guardar = next(w for w in buscar(ventana) if isinstance(w, tk.Button) and w.cget("text") == "Guardar…")
    guardar.invoke()
    _esperar(root, lambda: destino.is_file() and not app.ocupado.get())
    assert "Guardado" in app.estado.get()


def test_exportar_el_proyecto_completo_y_volver_a_importarlo(root, lote_con_vari, tmp_path, monkeypatch):
    """El diálogo ofrece "Proyecto completo" y Proyectos → Importar proyecto lo abre como uno nuevo."""
    from tkinter import filedialog, ttk

    app = _abrir(root, lote_con_vari)
    destino = tmp_path / "lote.papafield"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **_k: str(destino))
    app.espacio.dialogo_exportar()
    root.update()
    ventana = next(h for h in root.winfo_children() if isinstance(h, tk.Toplevel))

    def buscar(w):
        for h in w.winfo_children():
            yield h
            yield from buscar(h)

    combo = next(w for w in buscar(ventana) if isinstance(w, ttk.Combobox))
    assert "Proyecto completo" in combo.cget("values")[-1]
    combo.current(len(combo.cget("values")) - 1)
    next(w for w in buscar(ventana) if isinstance(w, tk.Button) and w.cget("text") == "Guardar…").invoke()
    _esperar(root, lambda: destino.is_file() and not app.ocupado.get())
    assert "Proyecto guardado" in app.estado.get()

    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_k: str(destino))
    app.importar_proyecto()
    _esperar(root, lambda: len(api.proyectos()) == 2 and not app.ocupado.get())
    assert "importado" in app.estado.get() and {p.name for p in api.proyectos()} == {"Lote prueba", "Lote prueba (2)"}


def test_la_pestana_info_muestra_la_calidad_del_cosido(root, lote_con_vari):
    """Sin calidad no hay sección; con ella, se ve cuántas fotos se ubicaron y las alertas."""
    from papa_field import cosido

    def textos(w):
        for h in w.winfo_children():
            if isinstance(h, tk.Label):
                yield h.cget("text")
            yield from textos(h)

    app = _abrir(root, lote_con_vari)
    app.espacio.set_tab("info")
    root.update()
    assert "CALIDAD DEL COSIDO" not in " ".join(textos(root))
    cosido.guardar_calidad(lote_con_vari, "ms", {"fotos": 100, "ubicadas": 60, "segundos": 90, "etapas": []})
    app.espacio.set_tab("visual")
    app.espacio.set_tab("info")
    root.update()
    todo = " ".join(textos(root))
    assert "CALIDAD DEL COSIDO" in todo and "Multiespectral · Revisalo" in todo and "60 de 100" in todo
    assert "Solo se ubicaron 60 de 100 fotos" in todo


def test_estado_de_proceso_de_una_carpeta_del_deposito():
    """El Depósito dice si una carpeta ya se procesó (y se puede borrar) o qué falta procesar."""
    from papa_field.app import _estado_de_proceso

    vuelo = {"rgb": 1690, "ms": 6760, "images": 8450, "bytes": 84_000_000_000}
    assert _estado_de_proceso(vuelo, None)[0].startswith("Todavía no se procesó")
    parcial = _estado_de_proceso(vuelo, {"sensores": ["rgb"], "proyectos": ["Ruta 2"]})
    assert "Falta procesar: multiespectral" in parcial[0]
    completo = _estado_de_proceso(vuelo, {"sensores": ["rgb", "ms"], "proyectos": ["Ruta 2", "Otro"]})
    assert "RGB y multiespectral" in completo[0] and "Ruta 2, Otro" in completo[0] and "78.2 GB" in completo[0]
    solo_rgb = {"rgb": 392, "ms": 0, "images": 392, "bytes": 3_000_000_000}
    assert "Falta" not in _estado_de_proceso(solo_rgb, {"sensores": ["rgb"], "proyectos": ["X"]})[0]
    assert _estado_de_proceso({"rgb": 0, "ms": 0, "images": 0, "bytes": 0}, None) is None


def test_el_deposito_muestra_lo_que_ocupa_y_lo_que_queda(root, lote_con_vari, fixtures):
    def textos(w):
        for h in w.winfo_children():
            if isinstance(h, tk.Label):
                yield h.cget("text")
            yield from textos(h)

    api.crear_vuelo("2026-09-18-espacio")
    api.subir_archivo("2026-09-18-espacio", fixtures / "vuelo" / "DJI_20260918110250_0001_D.JPG")
    app = _abrir(root, lote_con_vari)
    app.ver_deposito()
    root.update()
    todo = " ".join(textos(root))
    assert "El Depósito ocupa" in todo and "en 1 carpetas" in todo and "libres en este disco" in todo
    assert "Todavía no se procesó" in todo


def test_cambiar_de_carpeta_en_el_deposito_no_rehace_la_pantalla(root, lote_con_vari, fixtures, tmp_path):
    """Con 11.000 fotos cada clic tardaba ~2 s porque rehacía todo. Ahora cambia el resaltado y el
    panel de archivos, y la lista de una carpeta grande es un solo widget con todos los archivos."""
    foto = fixtures / "vuelo" / "DJI_20260918110250_0001_D.JPG"
    api.crear_vuelo("2026-09-18-grande")
    for numero in range(450):  # más de las 400 filas que antes se mostraban
        copia = tmp_path / f"DJI_20260918{numero:06d}_{numero:04d}_D.JPG"
        api.subir_archivo("2026-09-18-grande", _enlace(foto, copia))
    api.crear_vuelo("2026-09-19-otra")
    api.subir_archivo("2026-09-19-otra", foto)

    app = _abrir(root, lote_con_vari)
    app.ver_deposito()
    root.update()
    filas_antes = dict(app._deposito["filas"])
    app._elegir_vuelo("2026-09-18-grande")
    root.update()

    def textos(w, clase):
        for h in w.winfo_children():
            if isinstance(h, clase):
                yield h
            yield from textos(h, clase)

    (lista,) = [t for t in textos(app._deposito["detalle"], tk.Text)]
    assert int(lista.index("end-1c").split(".")[0]) == 450  # todas, sin el corte en 400
    assert lista.get("1.0", "1.end").endswith("KB") or "\t" in lista.get("1.0", "1.end")
    app._elegir_vuelo("2026-09-19-otra")
    root.update()
    assert app._deposito["filas"] == filas_antes  # las filas de la izquierda son las mismas, no se recrearon
    (lista,) = [t for t in textos(app._deposito["detalle"], tk.Text)]
    assert "DJI_20260918110250_0001_D.JPG" in lista.get("1.0", "end") and app.vuelo_elegido == "2026-09-19-otra"
    resaltada = [n for n, (fila, _t, _s) in app._deposito["filas"].items() if str(fila.cget("highlightbackground")) == "#10b981"]
    assert resaltada == ["2026-09-19-otra"]


def _enlace(origen, destino):
    import os
    import shutil

    if not destino.exists():
        try:
            os.link(origen, destino)
        except OSError:
            shutil.copyfile(origen, destino)
    return destino

"""La desktop sobre la API de la web, en el mismo proceso: lo que hace cada pantalla."""

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from papa_field import api, backend


def _roles(project_id):
    return [zona.role for zona in api.zonas(project_id)]


def test_la_base_la_crea_alembic_con_las_tablas_de_la_web(home):
    from sqlalchemy import inspect

    from app.core.db import engine

    tablas = set(inspect(engine).get_table_names())
    assert {"alembic_version", "projects", "layers", "zones", "tasks", "odm_jobs", "fields"} <= tablas
    assert (home / "papa.db").is_file()


def test_proyectos_crear_listar_y_borrar():
    a = api.crear_proyecto("A")
    b = api.crear_proyecto("  ")
    assert b.name == "Proyecto sin nombre"
    assert {p.id for p in api.proyectos()} == {a.id, b.id}
    api.borrar_proyecto(a.id)
    assert [p.id for p in api.proyectos()] == [b.id]
    with pytest.raises(api.ErrorUsuario, match="no encontrado"):
        api.proyecto(a.id)


def test_capas_con_los_nombres_de_la_web(lote_con_vari):
    detalle = api.proyecto(lote_con_vari)
    capas = {capa.kind: capa for capa in detalle.layers}
    assert set(capas) == {"orthomosaic", "vari", "tgi"}
    assert capas["orthomosaic"].filename == "rgb.tif"
    assert capas["vari"].cog_path.endswith("vari_cog.tif")
    assert round(capas["orthomosaic"].gsd_cm) == 20


def test_un_error_de_la_web_llega_como_mensaje(lote_con_vari):
    with pytest.raises(api.ErrorUsuario, match="multiespectral"):
        api.generar_indices(lote_con_vari, ["ndvi"])


def test_las_tareas_son_las_de_la_web_y_no_se_pisan(lote_con_vari):
    primera = api.zonas_de_indice(lote_con_vari, "vari")
    with pytest.raises(api.ErrorUsuario, match="en curso"):
        api.zonas_de_indice(lote_con_vari, "tgi")
    creadas = api.esperar(lote_con_vari, primera)
    assert [z["name"] for z in creadas] == ["Suelo", "Débil", "Media", "Vigorosa"]
    otras = api.esperar(lote_con_vari, api.zonas_de_indice(lote_con_vari, "tgi"))
    assert all("TGI" in z["description"] for z in otras)
    assert _roles(lote_con_vari).count("vari_class") == len(otras)


def test_lecturas_con_sus_clases(lote_con_vari):
    nombres = {
        recipe: [z["name"] for z in api.esperar(lote_con_vari, api.lectura(lote_con_vari, recipe))]
        for recipe in ("barbecho", "pastizal", "papa")
    }
    assert nombres == {
        "barbecho": ["Suelo", "Maleza"],
        "pastizal": ["Suelo", "Cubierta rala", "Cubierta densa"],
        "papa": ["Suelo", "Emergencia", "Lomos"],
    }


def test_un_solo_lote(lote_con_vari, fixtures):
    auto = api.esperar(lote_con_vari, api.detectar_lote(lote_con_vari, "vari"))
    importado = api.importar_lote(lote_con_vari, fixtures / "lote.kml")
    assert _roles(lote_con_vari).count("boundary") == 1
    api.usar_como_lote(lote_con_vari, auto["id"])
    roles = {z.id: z.role for z in api.zonas(lote_con_vari)}
    assert roles[auto["id"]] == "boundary" and roles[importado.id] == "annotation"


def test_lote_margen_y_histograma(lote_con_vari, fixtures):
    assert not api.histograma(lote_con_vari, "vari").clipped
    api.importar_lote(lote_con_vari, fixtures / "lote.geojson")
    assert api.histograma(lote_con_vari, "vari").clipped
    assert api.actualizar_proyecto(lote_con_vari, buffer_m=120).buffer_m == 80


def test_fecha_del_vuelo_cargada_a_mano_en_hora_argentina(lote_con_vari):
    art = timezone(timedelta(hours=-3))
    salida = api.actualizar_proyecto(lote_con_vari, flight_started_at=datetime(2026, 9, 18, 11, 2, tzinfo=art))
    assert salida.flight_started_at == datetime(2026, 9, 18, 14, 2, tzinfo=timezone.utc)
    assert api.actualizar_proyecto(lote_con_vari, flight_started_at=None).flight_started_at is None


def test_dosis_con_precio_y_shapefile(lote_con_vari):
    import shapefile

    clases = api.esperar(lote_con_vari, api.lectura(lote_con_vari, "barbecho"))
    api.actualizar_zona(lote_con_vari, clases[0]["id"], dose=100)
    api.actualizar_proyecto(lote_con_vari, dose_product="Urea", dose_unit="kg", dose_price=2.5)
    datos = api.cultivo(lote_con_vari)
    assert datos.dose_cost == pytest.approx(100 * clases[0]["area_ha"] * 2.5)
    with zipfile.ZipFile(io.BytesIO(api.dosis_zip(lote_con_vari))) as archivo:
        lector = shapefile.Reader(dbf=io.BytesIO(archivo.read("dosis.dbf")))
        assert [campo[0] for campo in lector.fields[1:]] == ["NOMBRE", "HA", "DOSIS", "TOTAL", "COSTO"]


def test_informe_con_titiler_local(lote_con_vari, fixtures, tmp_path):
    api.importar_lote(lote_con_vari, fixtures / "lote.geojson")
    api.esperar(lote_con_vari, api.lectura(lote_con_vari, "papa"))
    resultado = api.esperar(lote_con_vari, api.pedir_informe(lote_con_vari, index_kind="vari", notes="Notas"), limite=300)
    destino = api.guardar_informe(lote_con_vari, resultado, tmp_path / "informe.pdf")
    assert destino.read_bytes()[:5] == b"%PDF-"
    assert destino.stat().st_size > 100_000  # con las vistas previas de TiTiler adentro
    with pytest.raises(api.ErrorUsuario, match="ya se descargó"):
        api.guardar_informe(lote_con_vari, resultado, tmp_path / "otra.pdf")
    assert api.proyecto(lote_con_vari).notes == "Notas"


def test_muestreo_y_archivos(lote_con_vari, fixtures):
    api.importar_lote(lote_con_vari, fixtures / "lote.geojson")
    api.esperar(lote_con_vari, api.lectura(lote_con_vari, "papa"))
    puntos = api.puntos_muestreo(lote_con_vari, 2)
    assert puntos and {"name", "lon", "lat", "color", "zone_id"} <= set(puntos[0])
    assert b"<kml" in api.muestreo_archivo(lote_con_vari, 2, "kml")
    assert b"<wpt" in api.muestreo_archivo(lote_con_vari, 2, "gpx")


def test_el_muestreo_que_no_termina_se_corta(monkeypatch):
    """Con el mosaico de prueba, muestreo.py de la web no termina: la desktop lo corta."""
    project = api.crear_proyecto("Muestra")
    api.mosaico_de_prueba(project.id)
    api.esperar(project.id, api.generar_indices(project.id, ["vari"]))
    api.esperar(project.id, api.detectar_lote(project.id, "vari"))
    api.esperar(project.id, api.zonas_de_indice(project.id, "vari"))
    monkeypatch.setattr(api, "MUESTREO_MAX_S", 3)
    with pytest.raises(api.ErrorUsuario, match="se cortó"):
        api.puntos_muestreo(project.id, 3)


def test_lote_en_el_tiempo_canopia_y_comparacion(lote_multiespectral, fixtures):
    from app.core.config import settings

    otro = api.crear_proyecto("Vuelo anterior")
    origen = settings.projects_dir / lote_multiespectral
    destino = settings.projects_dir / otro.id
    destino.mkdir(parents=True, exist_ok=True)
    for kind in ("ndvi", "ndre"):
        (destino / f"{kind}_cog.tif").write_bytes((origen / f"{kind}_cog.tif").read_bytes())
    api.proyecto(otro.id)
    for project_id in (lote_multiespectral, otro.id):
        api.importar_lote(project_id, fixtures / "lote.geojson")
    with pytest.raises(api.ErrorUsuario, match="mismo lote"):
        api.comparar_vuelos(lote_multiespectral, otro.id, "ndvi")
    art = timezone(timedelta(hours=-3))
    for project_id, dia in ((otro.id, 10), (lote_multiespectral, 20)):
        api.actualizar_proyecto(project_id, field_name="Otamendi", flight_started_at=datetime(2026, 9, dia, 11, 0, tzinfo=art))
    assert api.medir_canopia(lote_multiespectral).canopy_kind == "ndvi"
    api.esperar(lote_multiespectral, api.actualizar_curva(lote_multiespectral))
    datos = api.cultivo(lote_multiespectral)
    assert len(datos.flights) == 2 and all(f.ndvi_mean is not None for f in datos.flights)
    api.esperar(lote_multiespectral, api.comparar_vuelos(lote_multiespectral, otro.id, "ndre"))
    datos = api.cultivo(lote_multiespectral)
    assert datos.desiccation.ndre_drop == pytest.approx(0, abs=1e-6)
    assert "difference" in {capa.kind for capa in api.proyecto(lote_multiespectral).layers}


def test_otra_carpeta_es_otra_base(tmp_path):
    api.crear_proyecto("En la primera")
    backend.usar_carpeta(tmp_path / "otra")
    assert api.proyectos() == []
    fc = api.exportar_zonas(api.crear_proyecto("B").id)
    assert json.dumps(fc) and fc["type"] == "FeatureCollection"


def test_exportar_el_ortomosaico_como_geotiff(lote_con_vari, tmp_path):
    """Exportar ortomosaico: copia el GeoTIFF de la capa, igual que está en el proyecto."""
    import rasterio

    destino = api.exportar_capa(lote_con_vari, "orthomosaic", tmp_path / "salida.tif")
    assert destino.is_file() and not (tmp_path / "salida.tif.parte").exists()
    with rasterio.open(destino) as raster:
        assert raster.crs and raster.count >= 3 and raster.width > 0
    api.exportar_capa(lote_con_vari, "vari", tmp_path / "vari.tif")
    with pytest.raises(api.ErrorUsuario, match="no tiene archivo"):
        api.exportar_capa(lote_con_vari, "ndvi", tmp_path / "ndvi.tif")
    with pytest.raises(api.ErrorUsuario, match="desconocida"):
        api.exportar_capa(lote_con_vari, "otra", tmp_path / "x.tif")
    with pytest.raises(api.ErrorUsuario, match="No se"):
        api.exportar_capa(lote_con_vari, "orthomosaic", tmp_path / "no_existe" / "x.tif")


def test_exportar_sigue_andando_con_la_prueba_vencida(lote_con_vari, tmp_path):
    from datetime import date, timedelta

    from papa_field import licencia

    datos = licencia._leer()
    datos["desde"] = (date.today() - timedelta(days=40)).isoformat()
    licencia._guardar(datos)
    assert licencia.estado().solo_lectura
    assert api.exportar_capa(lote_con_vari, "orthomosaic", tmp_path / "salida.tif").is_file()

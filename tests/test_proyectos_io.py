"""Un proyecto completo en un archivo: ida y vuelta, sin pisar nada y rechazando lo que no es."""

import json
import zipfile

import pytest

from papa_field import api, licencia, proyectos_io


def _con_zonas(project_id):
    api.crear_zona(project_id, name="LOTE", role="boundary", color="#ffffff", geojson={
        "type": "Polygon", "coordinates": [[[-57.64, -37.786], [-57.639, -37.786], [-57.639, -37.785], [-57.64, -37.786]]],
    })
    api.actualizar_proyecto(project_id, notes="Notas del operador", dose_product="Urea", dose_price=1.5)


def test_exportar_e_importar_un_proyecto(lote_con_vari, tmp_path):
    _con_zonas(lote_con_vari)
    original = api.proyecto(lote_con_vari)
    destino = proyectos_io.exportar(lote_con_vari, tmp_path / "lote.papafield")
    assert destino.is_file() and not (tmp_path / "lote.papafield.parte").exists()
    with zipfile.ZipFile(destino) as paquete:
        manifiesto = json.loads(paquete.read("manifest.json"))
        assert {"orthomosaic_cog.tif", "vari_cog.tif", "tgi_cog.tif"} <= set(paquete.namelist())
    assert manifiesto["formato"] == 1 and len(manifiesto["zonas"]) == 1 and manifiesto["proyecto"]["notes"] == "Notas del operador"

    nuevo = proyectos_io.importar(destino)
    assert nuevo.id != original.id and nuevo.name == "Lote prueba (2)"  # no pisa al existente
    assert {c.kind for c in nuevo.layers} == {c.kind for c in original.layers}
    assert [z.role for z in api.zonas(nuevo.id)] == ["boundary"]
    viejo = {c.kind: c for c in original.layers}
    for capa in nuevo.layers:
        assert (capa.value_min, capa.value_max) == (viejo[capa.kind].value_min, viejo[capa.kind].value_max)
        assert (capa.width, capa.height) == (viejo[capa.kind].width, viejo[capa.kind].height)
    assert api.proyecto(nuevo.id).notes == "Notas del operador"
    # El original sigue igual.
    assert [c.kind for c in api.proyecto(lote_con_vari).layers] == [c.kind for c in original.layers]
    # La copia se puede exportar otra vez (sirve para pasarlo de mano en mano).
    assert proyectos_io.exportar(nuevo.id, tmp_path / "otra.papafield").is_file()


def test_se_exporta_con_la_prueba_vencida_pero_no_se_importa(lote_con_vari, tmp_path):
    from datetime import date, timedelta

    destino = proyectos_io.exportar(lote_con_vari, tmp_path / "lote.papafield")
    datos = licencia._leer()
    datos["desde"] = (date.today() - timedelta(days=40)).isoformat()
    licencia._guardar(datos)
    assert proyectos_io.exportar(lote_con_vari, tmp_path / "otro.papafield").is_file()
    with pytest.raises(api.ErrorUsuario, match="solo lectura"):
        proyectos_io.importar(destino)


def test_importar_rechaza_lo_que_no_es_un_proyecto(tmp_path):
    ajeno = tmp_path / "ajeno.papafield"
    ajeno.write_bytes(b"no es un zip")
    with pytest.raises(api.ErrorUsuario, match="no es un proyecto"):
        proyectos_io.importar(ajeno)
    sin_manifiesto = tmp_path / "vacio.papafield"
    with zipfile.ZipFile(sin_manifiesto, "w") as z:
        z.writestr("otra_cosa.txt", "hola")
    with pytest.raises(api.ErrorUsuario, match="no es un proyecto"):
        proyectos_io.importar(sin_manifiesto)
    futuro = tmp_path / "futuro.papafield"
    with zipfile.ZipFile(futuro, "w") as z:
        z.writestr("manifest.json", json.dumps({"formato": 99}))
    with pytest.raises(api.ErrorUsuario, match="más nueva"):
        proyectos_io.importar(futuro)
    assert api.proyectos() == []  # ninguno dejó un proyecto a medias


def test_un_archivo_con_rutas_raras_no_escribe_fuera_del_proyecto(lote_con_vari, tmp_path):
    destino = proyectos_io.exportar(lote_con_vari, tmp_path / "lote.papafield")
    malo = tmp_path / "malo.papafield"
    with zipfile.ZipFile(destino) as origen, zipfile.ZipFile(malo, "w") as z:
        manifiesto = json.loads(origen.read("manifest.json"))
        manifiesto["capas"][0]["archivo"] = "../../afuera.tif"
        z.writestr("manifest.json", json.dumps(manifiesto))
        z.writestr("../../afuera.tif", b"x")
    nuevo = proyectos_io.importar(malo)
    assert not list(tmp_path.glob("**/afuera.tif")) and not nuevo.layers

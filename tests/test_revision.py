"""Revisión previa de un vuelo: bloqueos, avisos, espacio y tiempo estimado."""

import io
from collections import namedtuple

from PIL import Image

from papa_field import api, cosido, revision


def _vuelo(fixtures, nombre="2026-09-18-revision") -> str:
    api.crear_vuelo(nombre)
    for foto in (fixtures / "vuelo").iterdir():
        api.subir_archivo(nombre, foto)
    return nombre


def _foto_sin_gps(tmp_path, nombre: str):
    ruta = tmp_path / nombre
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, "JPEG")
    ruta.write_bytes(buffer.getvalue())
    return ruta


def test_un_vuelo_sano_se_puede_procesar_y_estima_el_tiempo(fixtures):
    resultado = revision.revisar(_vuelo(fixtures), "rgb")
    assert resultado["disparos"] == 3 and not resultado["bloqueado"]
    assert resultado["avisos"] == [] and resultado["estimado_s"] > 0 and not resultado["estimado_propio"]
    # Con lo que tardaron cosidos anteriores en esta computadora, la estimación pasa a ser propia.
    revision.anotar_duracion("rgb", 1000, 2000)  # 2 s por disparo
    propio = revision.revisar(_vuelo(fixtures), "rgb")
    assert propio["estimado_propio"] and propio["estimado_s"] == 6


def test_menos_de_tres_fotos_o_sin_gps_bloquea(fixtures, tmp_path):
    api.crear_vuelo("2026-09-18-vacio")
    api.subir_archivo("2026-09-18-vacio", fixtures / "vuelo" / "DJI_20260918110250_0001_D.JPG")
    chico = revision.revisar("2026-09-18-vacio", "rgb")
    assert chico["bloqueado"] and "al menos 3 fotos" in chico["avisos"][0][1]

    api.crear_vuelo("2026-09-18-sin-gps")
    for numero in (1, 2, 3):
        api.subir_archivo("2026-09-18-sin-gps", _foto_sin_gps(tmp_path, f"DJI_20260918110{numero}00_000{numero}_D.JPG"))
    sin_gps = revision.revisar("2026-09-18-sin-gps", "rgb")
    assert sin_gps["bloqueado"] and any("GPS" in texto for _n, texto in sin_gps["avisos"])


def test_varias_baterias_y_disparos_incompletos(fixtures, tmp_path):
    nombre = _vuelo(fixtures)
    mrk = next((fixtures / "vuelo").glob("*.MRK"))
    copia = tmp_path / "DJI_202609181128_002_Timestamp.MRK"
    copia.write_bytes(mrk.read_bytes())
    api.subir_archivo(nombre, copia)
    avisos = revision.revisar(nombre, "rgb")["avisos"]
    assert ("info", "Hay 2 vuelos juntos (uno por batería): se cosen juntos, ubicando cada foto por su GPS.") in avisos

    api.crear_vuelo("2026-09-18-ms")
    for numero, bandas in ((1, "G R RE NIR"), (2, "G R RE NIR"), (3, "G R RE NIR"), (4, "G NIR")):
        for banda in bandas.split():
            ruta = tmp_path / f"DJI_2026091811{numero:02d}00_{numero:04d}_MS_{banda}.TIF"
            ruta.write_bytes(b"II*\x00")
            api.subir_archivo("2026-09-18-ms", ruta)
    ms = revision.revisar("2026-09-18-ms", "ms")
    assert ms["disparos"] == 3 and ("aviso", "1 disparos no tienen las 4 bandas y se omiten.") in ms["avisos"]


def test_avisa_si_ya_se_proceso_y_si_falta_lugar(surco_simulado, fixtures, monkeypatch):
    proyecto = api.crear_proyecto("Revisión")
    nombre = _vuelo(fixtures)
    cosido.empezar(proyecto.id, nombre, "rapido", "rgb")
    import time

    fin = time.monotonic() + 30
    while "exit_code" not in cosido.estado(proyecto.id) and time.monotonic() < fin:
        time.sleep(0.2)
    cosido.revisar(proyecto.id)
    avisos = revision.revisar(nombre, "rgb", proyecto.id)["avisos"]
    assert any(n == "info" and "ya se procesó" in t for n, t in avisos)
    assert not any("ya se procesó" in t for _n, t in revision.revisar(nombre, "rgb", None)["avisos"])

    Uso = namedtuple("Uso", "total used free")
    monkeypatch.setattr(revision.shutil, "disk_usage", lambda _r: Uso(10**12, 10**12 - 5_000_000, 5_000_000))
    escaso = revision.revisar(nombre, "rgb")
    assert any(n == "bloqueo" and "No alcanza el lugar" in t for n, t in escaso["avisos"]) and escaso["bloqueado"]

    # Entre el 70 % y el 100 % de lo estimado: se puede procesar, con aviso.
    justo = int(escaso["necesario"] * 0.85)
    monkeypatch.setattr(revision.shutil, "disk_usage", lambda _r: Uso(10**12, 10**12 - justo, justo))
    medio = revision.revisar(nombre, "rgb")
    assert any(n == "aviso" and "Puede faltar lugar" in t for n, t in medio["avisos"]) and not medio["bloqueado"]

    # El preset Calidad necesita más lugar que el Rápido, y el aviso sugiere el Rápido.
    calidad = revision.revisar(nombre, "rgb", None, "calidad")
    assert calidad["necesario"] == 2 * escaso["necesario"]
    assert any("preset Rápido" in t for _n, t in calidad["avisos"])

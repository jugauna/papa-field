"""Surco, el motor de cosido: funciones del motor y el circuito del trabajo en la app
(lanzar, avance, carga del resultado, cancelar) con un proceso simulado que termina enseguida."""

import json
import shutil
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest
import rasterio

from papa_field import api, cosido, surco
from papa_field.surco import motor


def test_posiciones_del_mrk_y_del_exif(fixtures, tmp_path):
    nombres = sorted(p.name for p in (fixtures / "vuelo").glob("*_D.JPG"))
    del_mrk = motor.leer_posiciones(fixtures / "vuelo", nombres)
    assert set(del_mrk) == set(nombres)
    lat, lon, alt = del_mrk[nombres[0]]
    assert (lat, lon) == (-37.786523, -57.6440767)  # del .MRK (este no trae altura: va la del EXIF)

    # Sin .MRK (otro dron): el GPS del EXIF de cada foto.
    sin_mrk = tmp_path / "vuelo"
    sin_mrk.mkdir()
    for nombre in nombres:
        shutil.copy(fixtures / "vuelo" / nombre, sin_mrk / nombre)
    del_exif = motor.leer_posiciones(sin_mrk, nombres)
    assert set(del_exif) == set(nombres)
    assert abs(del_exif[nombres[0]][0] - lat) < 1e-3 and abs(del_exif[nombres[0]][1] - lon) < 1e-3


def test_varias_baterias_con_la_misma_numeracion(tmp_path, monkeypatch):
    """Tres vuelos de CAMPO 2027 en una carpeta: cada .MRK numera desde 0001 y el último leído
    pisaba a los otros (fotos a 1,2 km de su lugar). Ahora decide el GPS de la foto, con los
    vuelos en subcarpetas o sueltos en la misma carpeta (como quedan en el Depósito)."""
    vuelos = {"bateria1": (-37.7870, -57.6450), "bateria2": (-37.7820, -57.6400)}
    exif = {}
    for plano in (False, True):
        carpeta = tmp_path / ("plano" if plano else "anidado")
        nombres = []
        for vuelo, (lat, lon) in vuelos.items():
            destino = carpeta if plano else carpeta / vuelo
            destino.mkdir(parents=True, exist_ok=True)
            lineas = []
            for numero in (1, 2):
                nombre = f"DJI_{vuelo}_{numero:04d}_D.JPG"
                (destino / nombre).write_bytes(b"")
                relativo = str((destino / nombre).relative_to(carpeta))
                nombres.append(relativo)
                exif[relativo] = (lat + numero * 1e-4, lon, 40.0)
                lineas.append(f"{numero}\t2026-09-18\t{lat + numero * 1e-4 + 1e-6:.7f},Lat\t{lon:.7f},Lon\t{60 + numero}.0,Ellh\r\n")
            (destino / f"{vuelo}_Timestamp.MRK").write_text("".join(lineas), encoding="latin-1")
        monkeypatch.setattr(motor, "gps_exif", lambda ruta, c=carpeta: exif.get(str(ruta.relative_to(c))))
        posiciones = motor.leer_posiciones(carpeta, nombres)
        for nombre in nombres:
            lat, lon, alt = posiciones[nombre]
            assert abs(lat - exif[nombre][0]) < 1e-5 and lon == exif[nombre][1], nombre
            assert alt in (61.0, 62.0)  # la altura elipsoidal del .MRK, no la del EXIF


def test_orientacion_de_la_camara():
    # Mirando para abajo con rumbo norte: la derecha de la foto es el este y lo de arriba, el norte.
    R = motor.rotacion_camara(0.0, -90.0)
    assert np.allclose(R[0], [1, 0, 0])  # x de la cámara = este
    assert np.allclose(R[1], [0, -1, 0])  # y (hacia abajo en la foto) = sur
    assert np.allclose(R[2], [0, 0, -1])  # mira hacia abajo
    # Rumbo este: lo de arriba de la foto apunta al este.
    assert np.allclose(-motor.rotacion_camara(90.0, -90.0)[1], [1, 0, 0], atol=1e-9)
    assert motor.diferencia_angular(-102, 78) == pytest.approx(180)


def _vuelo_en_deposito(fixtures) -> str:
    nombre = api.crear_vuelo("2026-09-18-surco")["name"]
    for foto in (fixtures / "vuelo").iterdir():
        api.subir_archivo(nombre, foto)
    return nombre


def _esperar_fin(project_id: str, limite: float = 30.0) -> dict:
    import time

    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        estado = cosido.estado(project_id)
        if "exit_code" in estado:
            return estado
        time.sleep(0.2)
    raise AssertionError(f"Surco no terminó: {estado}")


def test_rgb_va_con_surco_y_el_resultado_entra_al_proyecto(surco_simulado, fixtures):
    proyecto = api.crear_proyecto("Vuelo con Surco")
    vuelo = _vuelo_en_deposito(fixtures)
    estado = cosido.empezar(proyecto.id, vuelo, "rapido", "rgb")
    assert estado["motor"] == cosido.SURCO and estado["status"] == "running"
    pedido = json.loads((cosido._carpeta_surco(proyecto.id) / surco.PEDIDO).read_text(encoding="utf-8"))
    assert len(pedido["nombres"]) == 3 and pedido["preset"] == "rapido"

    estado = _esperar_fin(proyecto.id)
    assert estado["exit_code"] == 0
    final = cosido.revisar(proyecto.id)
    assert final["status"] == "completed"
    assert "Surco" in final["message"] and "6.9 cm" in final["message"]
    assert "modelo de superficie" in final["message"]
    assert {"orthomosaic", "dsm"} <= {capa.kind for capa in api.proyecto(proyecto.id).layers}
    # Lo intermedio se borra; queda el registro.
    assert not (cosido._carpeta_surco(proyecto.id) / "orto.tif").exists()
    assert not (cosido._carpeta_surco(proyecto.id) / "dsm.tif").exists()


def test_cancelar_surco(surco_simulado, fixtures):
    proyecto = api.crear_proyecto("Cancelar")
    vuelo = _vuelo_en_deposito(fixtures)
    trabajo = cosido._carpeta_surco(proyecto.id)
    # El proceso simulado se queda colgado si existe "colgar" (se crea antes de lanzar).
    real_lanzar = surco.lanzar

    def lanzar_colgado(trabajo_, *args, **kwargs):
        trabajo_.mkdir(parents=True, exist_ok=True)
        (trabajo_ / "colgar").write_text("1")
        return real_lanzar(trabajo_, *args, **kwargs)

    surco.lanzar = lanzar_colgado
    try:
        cosido.empezar(proyecto.id, vuelo, "rapido", "rgb")
    finally:
        surco.lanzar = real_lanzar
    import time

    time.sleep(1.0)
    assert cosido.estado(proyecto.id)["status"] == "running"
    estado = cosido.cancelar(proyecto.id)
    assert estado["status"] == "canceled"
    assert not surco._vivo(json.loads((trabajo / surco.PROCESO).read_text())["pid"])


def test_surco_cortado_sin_terminar(surco_simulado, fixtures, monkeypatch):
    """Si el proceso muere sin dejar resultado (por ejemplo, al cerrar la app), el trabajo falla con
    un mensaje claro en vez de quedar 'armando el mapa' para siempre."""
    monkeypatch.setattr(surco, "comando", lambda trabajo: [sys.executable, "-c", "import sys; sys.exit(9)"])
    proyecto = api.crear_proyecto("Cortado")
    cosido.empezar(proyecto.id, _vuelo_en_deposito(fixtures), "rapido", "rgb")
    estado = _esperar_fin(proyecto.id)
    assert estado["exit_code"] == 3
    final = cosido.revisar(proyecto.id)
    assert final["status"] == "failed" and "Volvé a procesar" in final["message"]


def test_cosido_fallido_libera_el_lugar(surco_simulado, fixtures, monkeypatch):
    """Un cosido que no terminó borra su base de puntos y el mosaico a medias: ocupan varios GB."""
    monkeypatch.setattr(surco, "comando", lambda trabajo: [sys.executable, "-c", "import sys; sys.exit(9)"])
    proyecto = api.crear_proyecto("Fallido")
    cosido.empezar(proyecto.id, _vuelo_en_deposito(fixtures), "rapido", "rgb")
    carpeta = cosido._carpeta_surco(proyecto.id)
    (carpeta / "trabajo").mkdir(parents=True, exist_ok=True)
    (carpeta / "trabajo" / "base.db").write_bytes(b"x" * 1000)
    (carpeta / "orto.tif").write_bytes(b"x" * 1000)
    _esperar_fin(proyecto.id)
    assert cosido.revisar(proyecto.id)["status"] == "failed"
    assert not (carpeta / "trabajo").exists() and not (carpeta / "orto.tif").exists()


def test_disco_lleno_se_dice_en_vez_de_pedir_que_se_reintente(tmp_path):
    """Sin lugar, Surco no puede ni escribir fin.json: la causa se lee del final de su registro."""
    (tmp_path / surco.PROCESO).write_text(json.dumps({"pid": 99999999, "aparte": True}), encoding="utf-8")
    (tmp_path / surco.REGISTRO).write_text(
        "E20261022 database.cc:464] SQLite error: database or disk is full\n"
        "OSError: [Errno 28] No space left on device: 'estado.tmp'\n",
        encoding="utf-8",
    )
    fin = surco.consultar(tmp_path)["fin"]
    assert fin["codigo"] == 3 and "Se llenó el disco" in fin["mensaje"] and "¿se cerró la app?" not in fin["mensaje"]
    (tmp_path / surco.REGISTRO).write_text("todo bien hasta que se cerró\n", encoding="utf-8")
    assert "¿se cerró la app?" in surco.consultar(tmp_path)["fin"]["mensaje"]


def test_vigilante_corta_cuando_el_disco_se_llena(tmp_path, monkeypatch):
    import threading
    from collections import namedtuple

    Uso = namedtuple("Uso", "total used free")
    monkeypatch.setattr(surco.shutil, "disk_usage", lambda _r: Uso(10**12, 10**12 - 10**8, 10**8))
    cortado = threading.Event()
    monkeypatch.setattr(surco.os, "_exit", lambda codigo: cortado.set())
    surco._vigilar_disco(tmp_path, cada=0.01)
    assert cortado.wait(5)
    fin = json.loads((tmp_path / surco.FIN).read_text(encoding="utf-8"))
    assert fin["codigo"] == 1 and "Se llenó el disco" in fin["mensaje"]


def test_avance_por_foto_durante_la_busqueda_de_puntos(tmp_path):
    (tmp_path / surco.ESTADO).write_text(json.dumps({"porcentaje": 2, "texto": "Buscando puntos en 811 fotos…"}), encoding="utf-8")
    (tmp_path / surco.REGISTRO).write_text(
        "I20261004 feature_extraction.cc:259] Processed file [75/811]\n"
        "I20261004 feature_extraction.cc:259] Processed file [406/811]\n",
        encoding="utf-8",
    )
    estado = surco.consultar(tmp_path)
    assert estado["texto"] == "Buscando puntos: foto 406 de 811…" and estado["porcentaje"] == 2 + round(33 * 406 / 811)


def test_multiespectral_agrupa_las_cuatro_bandas():
    from papa_field.surco import multiespectral as ms

    nombres = [f"DJI_1_000{n}_MS_{b}.TIF" for n in (1, 2) for b in ("G", "R", "RE", "NIR")] + ["DJI_1_0003_MS_G.TIF", "DJI_1_0001_D.JPG"]
    grupos = ms.agrupar(nombres)
    assert len(grupos) == 2  # el disparo 3 no tiene las 4 bandas y la foto RGB no cuenta
    assert set(next(iter(grupos.values()))) == {"G", "R", "RE", "NIR"}


def test_reflectancia_con_el_sensor_de_sol():
    from papa_field.surco import multiespectral as ms

    xmp = {"BlackLevel": "3200", "SensorGain": "1.0", "ExposureTime": "1000", "SensorGainAdjustment": "0.5", "Irradiance": "10000"}
    negro, factor = ms.factor_reflectancia(xmp)
    assert negro == 3200
    # Doble de luz del sol → mitad de reflectancia para el mismo valor medido.
    _, factor_doble = ms.factor_reflectancia(dict(xmp, Irradiance="20000"))
    assert factor_doble == pytest.approx(factor / 2)
    with pytest.raises(motor.ErrorSurco):
        ms.factor_reflectancia(dict(xmp, Irradiance="0"))


def test_alineacion_recupera_un_corrimiento_conocido():
    import cv2

    from papa_field.surco import multiespectral as ms

    # Una escena con lotes, alambrados y árboles: bordes como los de un vuelo real.
    rng = np.random.default_rng(3)
    base = np.full((600, 800), 300, np.float32)
    for _ in range(25):
        x, y, w, h = (int(v) for v in rng.integers([0, 0, 40, 40], [760, 560, 220, 160]))
        cv2.rectangle(base, (x, y), (x + w, y + h), float(rng.integers(100, 900)), -1)
    for _ in range(12):
        cv2.line(base, tuple(int(v) for v in rng.integers(0, 600, 2)), tuple(int(v) for v in rng.integers(0, 800, 2)), 1000.0, 2)
    for _ in range(30):
        cv2.circle(base, tuple(int(v) for v in rng.integers([0, 0], [800, 600])), int(rng.integers(4, 15)), 50.0, -1)
    H = np.array([[1, 0, -12.0], [0, 1, 7.0], [0, 0, 1]], np.float32)  # la banda está corrida 12 y 7 píxeles
    banda = cv2.warpPerspective(base, np.linalg.inv(H), (800, 600))
    resultado = ms._ecc(ms._bordes(base), ms._bordes(banda), factor=0.5)
    assert resultado is not None and resultado[0] > 0.8
    # Convención del motor: banda(H·x) ≈ referencia(x). La banda se armó con base(H·x), así que
    # la corrección medida es la inversa.
    assert resultado[1][0, 2] == pytest.approx(12, abs=0.5) and resultado[1][1, 2] == pytest.approx(-7, abs=0.5)


def test_el_cosido_deja_su_informe_para_el_portal(surco_simulado, fixtures, monkeypatch):
    """Cada cosido que termina queda anotado (resumen y alertas); uno cortado lleva el final del registro."""
    from papa_field import portal

    proyecto = api.crear_proyecto("Con informe")
    cosido.empezar(proyecto.id, _vuelo_en_deposito(fixtures), "rapido", "rgb")
    _esperar_fin(proyecto.id)
    assert cosido.revisar(proyecto.id)["status"] == "completed"
    (informe,) = portal._pendientes_crudos(portal.carpeta_datos() / portal.COSIDOS)
    assert informe["resultado"] == "ok" and informe["sensor"] == "rgb" and informe["fotos"] == 3
    assert informe["version"] and informe["cola"] == "" and informe["resolucion_cm"] == 6.9

    monkeypatch.setattr(surco, "comando", lambda trabajo: [sys.executable, "-c", "import sys; sys.exit(9)"])
    otro = api.crear_proyecto("Cortado con informe")
    vuelo = _vuelo_en_deposito(fixtures)
    cosido.empezar(otro.id, vuelo, "rapido", "rgb")
    _esperar_fin(otro.id)
    cosido.revisar(otro.id)
    (fallo,) = [i for i in portal._pendientes_crudos(portal.carpeta_datos() / portal.COSIDOS) if i["resultado"] == "fallo"]
    assert "Volvé a procesar" in fallo["mensaje"]


def test_alertas_de_un_cosido_sospechoso():
    sano = {"fotos": 1690, "ubicadas": 1690, "etapas": [["fotos con menos de 50 puntos devueltas al GPS: 22", 17.5], ["georreferencia (1690 fotos con posición, escala 1.001)", 0.2]]}
    assert cosido.alertas(sano) == []
    roto = {"fotos": 1690, "ubicadas": 1200, "etapas": [["fotos con menos de 50 puntos devueltas al GPS: 400", 1], ["georreferencia (1200 fotos con posición, escala 1.380)", 0.2]]}
    avisos = cosido.alertas(roto)
    assert len(avisos) == 3 and "1200 de 1690" in avisos[0] and "400 de 1690" in avisos[1] and "1.380" in avisos[2]


def test_quitar_picos_borra_parches_imposibles_y_deja_el_relieve_real():
    """3 parches de 5 x 5 m a más de 70 m de la mediana en 2 RUTA; un silo de 12 m sí es relieve."""
    rng = np.random.default_rng(1)
    campo = (42.0 + rng.normal(0, 0.4, (200, 300))).astype(np.float32)
    campo[50:55, 60:65] = 119.0  # pico hacia arriba
    campo[120:125, 200:205] = -103.0  # pico hacia abajo
    campo[10:12, 10:12] = 150.0  # punto suelto
    campo[100:108, 100:108] = 54.0  # un silo de 12 m: se queda
    campo[:, 250:] = np.nan  # fuera del vuelo: sin dato
    limpio, quitadas = motor.quitar_picos(campo, 1.0)
    assert quitadas == 25 + 25 + 4
    assert np.isnan(limpio[50:55, 60:65]).all() and np.isnan(limpio[120:125, 200:205]).all()
    assert (limpio[100:108, 100:108] == 54.0).all()
    assert np.isnan(limpio[:, 250:]).all() and not np.isnan(limpio[:, :250]).sum() == 0
    assert np.nanmax(limpio) < 60 and np.nanmin(limpio) > 38
    sano, cero = motor.quitar_picos(campo, 1.0, sobre=500.0, bajo=500.0)
    assert cero == 0 and sano is campo


def test_quitar_picos_distingue_un_pozo_falso_de_una_zanja_real():
    """2 RUTA, corrida del 19/10: un parche de 7 x 8 m a 16-26 m por debajo, que el límite de 40 m dejaba pasar."""
    rng = np.random.default_rng(3)
    campo = (42.0 + rng.normal(0, 0.3, (200, 300))).astype(np.float32)
    campo[80:88, 150:157] = 20.0  # pozo imposible: 22 m abajo
    campo[30:160, 60:63] -= 4.0  # una zanja de 4 m, de verdad
    campo[20:23, 200:230] += 25.0  # una cortina de árboles de 25 m
    limpio, quitadas = motor.quitar_picos(campo, 1.0)
    assert quitadas == 8 * 7 and np.isnan(limpio[80:88, 150:157]).all()
    assert not np.isnan(limpio[30:160, 60:63]).any() and not np.isnan(limpio[20:23, 200:230]).any()


def test_el_dsm_sale_sin_picos_con_puntos_de_un_modelo(tmp_path):
    """superficie() de punta a punta con un modelo simulado: la mayoría de los puntos sobre un plano
    y un grupito mal triangulado muy arriba."""
    from types import SimpleNamespace as N

    rng = np.random.default_rng(2)
    puntos = []
    for _ in range(40000):
        x, y = rng.uniform(0, 300), rng.uniform(0, 200)
        puntos.append(N(xyz=np.array([x, y, 2.0 + rng.normal(0, 0.1)]), error=0.5, track=N(length=lambda: 4)))
    for _ in range(40):  # el parche malo: 40 puntos a 100 m de altura en un cuadro de 4 x 4 m
        puntos.append(N(xyz=np.array([100 + rng.uniform(0, 4), 80 + rng.uniform(0, 4), 102.0]), error=0.5, track=N(length=lambda: 4)))
    rec = N(points3D={i: p for i, p in enumerate(puntos)})
    etapas = []
    assert motor.superficie(rec, (442000.0, 5818000.0, 40.0), 32721, tmp_path / "dsm.tif", N(etapa=etapas.append)) is True
    with rasterio.open(tmp_path / "dsm.tif") as dsm:
        alturas = dsm.read(1, masked=True)
    assert alturas.max() < 45 and alturas.min() > 38  # 40 m de origen + 2 m, sin el parche
    assert "celdas atípicas descartadas" in etapas[-1]


def test_la_calidad_del_cosido_queda_en_el_proyecto_por_sensor(surco_simulado, fixtures):
    proyecto = api.crear_proyecto("Con calidad")
    cosido.empezar(proyecto.id, _vuelo_en_deposito(fixtures), "rapido", "rgb")
    _esperar_fin(proyecto.id)
    assert cosido.revisar(proyecto.id)["status"] == "completed"
    (calidad,) = cosido.leer_calidad(proyecto.id)
    assert calidad["sensor"] == "rgb" and calidad["fotos"] == 3 and calidad["alertas"] == [] and calidad["resolucion_cm"] == 6.9

    # Un multiespectral sospechoso se suma, no pisa al RGB, y avisa en el mensaje del cosido.
    roto = {"fotos": 1690, "ubicadas": 1000, "segundos": 2000, "resolucion_cm": 7.9,
            "etapas": [["fotos con menos de 50 puntos devueltas al GPS: 300", 1], ["georreferencia (1000 fotos con posición, escala 1.250)", 0.2]]}
    guardado = cosido.guardar_calidad(proyecto.id, "ms", roto)
    assert [c["sensor"] for c in cosido.leer_calidad(proyecto.id)] == ["rgb", "ms"]
    assert guardado["devueltas_al_gps"] == 300 and guardado["escala"] == 1.25 and len(guardado["alertas"]) == 3


def test_el_deposito_sabe_que_vuelos_ya_se_procesaron(surco_simulado, fixtures):
    nombre = _vuelo_en_deposito(fixtures)
    assert cosido.vuelos_procesados() == {}
    proyecto = api.crear_proyecto("Procesado")
    cosido.empezar(proyecto.id, nombre, "rapido", "rgb")
    _esperar_fin(proyecto.id)
    cosido.revisar(proyecto.id)
    assert cosido.vuelos_procesados() == {nombre: {"sensores": ["rgb"], "proyectos": ["Procesado"]}}

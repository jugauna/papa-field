"""`Papa Field.exe --autoprueba`: corre el circuito completo en una carpeta temporal.

Sirve para revisar una instalación (GDAL, PROJ, el backend de la web con Alembic, el TiTiler
local y el PDF) sin tocar los proyectos. El resultado queda en autoprueba.txt, en la carpeta de datos.
"""

from __future__ import annotations

import tempfile
import time
import traceback
from pathlib import Path


def _muestreo_simple(api, project_id: str) -> list[dict]:
    """Un lote de 100 x 100 m con dos zonas rectangulares."""
    from papa_field import geo

    centro = (-57.64, -37.786)
    oeste = geo.geodesic_destination(centro, 270, 50)[0]
    este = geo.geodesic_destination(centro, 90, 50)[0]
    sur = geo.geodesic_destination(centro, 180, 50)[1]
    norte = geo.geodesic_destination(centro, 0, 50)[1]
    api.crear_zona(project_id, name="LOTE", role="boundary", color="#ffffff", geojson=geo.rectangulo((oeste, sur), (este, norte)))
    for nombre, color, desde, hasta in (
        ("Débil", "#e4c44a", (oeste, sur), (centro[0], norte)),
        ("Vigorosa", "#1b7a3d", (centro[0], sur), (este, norte)),
    ):
        api.crear_zona(project_id, name=nombre, role="vari_class", color=color, geojson=geo.rectangulo(desde, hasta))
    return api.puntos_muestreo(project_id, 3)


def _surco(temporal: Path) -> str:
    """Las librerías del motor cargan y el proceso aparte (--surco) arranca y contesta. Sin fotos,
    tiene que terminar diciendo que falta el pedido: un cosido real tarda minutos."""
    from papa_field import surco

    falta = surco.disponible()
    if falta:
        raise RuntimeError(f"Surco no carga: {falta}")
    import cv2
    import pycolmap

    trabajo = temporal / "surco"
    trabajo.mkdir()
    import subprocess

    import os
    import sys

    entorno = dict(os.environ)
    if not getattr(sys, "frozen", False):
        entorno["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    subprocess.run(surco.comando(trabajo), check=False, timeout=120, env=entorno, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    fin = surco._leer(trabajo / surco.FIN)
    if not fin or "pedido" not in fin.get("mensaje", ""):
        raise RuntimeError(f"El proceso de Surco no contestó como se esperaba: {fin}")
    return f"pycolmap {pycolmap.__version__}, OpenCV {cv2.__version__}, proceso aparte responde, {_multiespectral()}"


def _multiespectral() -> str:
    """El módulo multiespectral viaja en el .exe y alinea: una banda corrida 12 y 7 píxeles, en la
    misma escena de lotes, alambrados y árboles que tests/test_surco.py."""
    import cv2
    import numpy as np

    from papa_field.surco import multiespectral

    rng = np.random.default_rng(3)
    base = np.full((600, 800), 300, np.float32)
    for _ in range(25):
        x, y, w, h = (int(v) for v in rng.integers([0, 0, 40, 40], [760, 560, 220, 160]))
        cv2.rectangle(base, (x, y), (x + w, y + h), float(rng.integers(100, 900)), -1)
    for _ in range(12):
        cv2.line(base, tuple(int(v) for v in rng.integers(0, 600, 2)), tuple(int(v) for v in rng.integers(0, 800, 2)), 1000.0, 2)
    for _ in range(30):
        cv2.circle(base, tuple(int(v) for v in rng.integers([0, 0], [800, 600])), int(rng.integers(4, 15)), 50.0, -1)
    corrida = np.linalg.inv(np.array([[1, 0, -12.0], [0, 1, 7.0], [0, 0, 1]], np.float32))
    banda = cv2.warpPerspective(base, corrida, (800, 600))
    medida = multiespectral._ecc(multiespectral._bordes(base), multiespectral._bordes(banda), factor=0.5)
    if medida is None or abs(medida[1][0, 2] - 12) > 0.5 or abs(medida[1][1, 2] + 7) > 0.5:
        raise RuntimeError(f"La alineación de bandas no recuperó el corrimiento: {medida}")
    return "alineación de bandas bien"


def main() -> int:
    from papa_field.rutas import carpeta_datos

    salida = carpeta_datos() / "autoprueba.txt"
    lineas: list[str] = []
    ok = True
    from papa_field import configuracion

    # El informe de prueba se arma sin el mapa satelital (sin internet), pero la elección de la
    # persona vuelve como estaba: antes cada instalación le dejaba el satelital apagado.
    satelital = configuracion.leer().get("mapa_satelital", True)
    try:
        import papa_field
        from papa_field import backend, render

        temporal = Path(tempfile.mkdtemp(prefix="papa-field-autoprueba-"))
        backend.usar_carpeta(temporal)
        from papa_field import api
        from papa_field.app import _origen_web

        configuracion.guardar(mapa_satelital=False)
        lineas.append(f"Papa Field {papa_field.__version__} · web {_origen_web()}")
        pasos = []
        inicio = time.time()
        project = api.crear_proyecto("Autoprueba")
        detalle = api.mosaico_de_prueba(project.id)
        pasos.append(("Mosaico de prueba (COG)", [layer.kind for layer in detalle.layers]))
        capas = api.esperar(project.id, api.generar_indices(project.id, ["vari", "tgi"]))
        pasos.append(("VARI y TGI (tarea)", [capa["kind"] for capa in capas]))
        lote = api.esperar(project.id, api.detectar_lote(project.id, "vari"))
        pasos.append(("Detectar lote", f"{lote['area_ha']:.4f} ha"))
        zonas = api.esperar(project.id, api.zonas_de_indice(project.id, "vari"))
        pasos.append(("Zonas VARI", ", ".join(f"{z['name']} {z['area_ha']:.4f} ha" for z in zonas)))
        papa = api.esperar(project.id, api.lectura(project.id, "papa"))
        pasos.append(("Lectura Papa", ", ".join(z["name"] for z in papa)))
        cultivo = api.medir_canopia(project.id)
        pasos.append(("Canopia", f"{cultivo.canopy_pct:.1f} %"))
        resultado = api.esperar(project.id, api.pedir_informe(project.id, index_kind="vari"), limite=300)
        pdf = api.guardar_informe(project.id, resultado, temporal / "informe.pdf")
        pasos.append(("Informe PDF con TiTiler local", f"{pdf.stat().st_size // 1024} KB"))
        capa = next(layer for layer in api.proyecto(project.id).layers if layer.kind == "vari")
        imagen = render.colorear(
            render.leer(capa.cog_path, render.caja_mercator(capa.cog_path), 200, 150, (1,)),
            render.estilo_de("rescale=-0.2,0.3&colormap_name=rdylgn"),
        )
        pasos.append(("Render del mapa", f"{imagen.shape[1]}x{imagen.shape[0]}"))
        # Se prueba con zonas simples: lo que importa es el proceso aparte con tope de tiempo.
        otro = api.crear_proyecto("Autoprueba muestreo")
        pasos.append(("Muestreo en proceso aparte", f"{len(_muestreo_simple(api, otro.id))} puntos"))
        pasos.append(("Surco: motor y proceso aparte", _surco(temporal)))
        for nombre, valor in pasos:
            lineas.append(f"OK  {nombre}: {valor}")
        lineas.append(f"Todo bien en {time.time() - inicio:.1f} s")
    except Exception:  # noqa: BLE001 - el informe tiene que decir qué falló
        ok = False
        lineas.append("FALLÓ")
        lineas.append(traceback.format_exc())
    finally:
        configuracion.guardar(mapa_satelital=satelital)
    salida.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    return 0 if ok else 1

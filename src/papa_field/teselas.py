"""Mapa base satelital, el mismo que usa la web (ESRI World Imagery).

Las teselas se guardan en la carpeta de datos para que el lote se siga viendo sin internet.
"""

from __future__ import annotations

import io
import math
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from papa_field.rutas import carpeta_datos

URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
ORIGEN = 20037508.342789244
TAM = 256
# Como la fuente "esri" de MapCanvas.tsx: hasta 18 y después se estira.
ZOOM_MAX = 18
MAX_TESELAS = 120
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="teselas")
_bloqueo = threading.Lock()
_fallidas: set[tuple[int, int, int]] = set()


def _cache(z: int, x: int, y: int) -> Path:
    return carpeta_datos() / "teselas" / str(z) / str(x) / f"{y}.jpg"


def _es_cartel(imagen: Image.Image) -> bool:
    """La tesela gris "Map data not yet available" que ESRI devuelve donde no tiene imagen a ese
    zoom (pasa en zonas rurales a zoom 17-18): gris parejo, casi sin variación de color."""
    import numpy as np

    a = np.asarray(imagen.resize((64, 64)), dtype=np.float32)
    medias = a.mean(axis=(0, 1))
    return bool(190 <= medias.mean() <= 220 and a.std(axis=(0, 1)).max() < 14 and medias.max() - medias.min() < 4)


def tesela(z: int, x: int, y: int, bajar: bool) -> Image.Image | None:
    """La tesela del zoom pedido o, si ESRI no tiene imagen ahí, la del zoom anterior agrandada."""
    imagen = _tesela_cruda(z, x, y, bajar)
    if imagen is None or not _es_cartel(imagen) or z <= 1:
        return imagen
    madre = tesela(z - 1, x // 2, y // 2, bajar)
    if madre is None:
        return None
    mitad = TAM // 2
    izquierda, arriba = (x % 2) * mitad, (y % 2) * mitad
    return madre.crop((izquierda, arriba, izquierda + mitad, arriba + mitad)).resize((TAM, TAM), Image.Resampling.BILINEAR)


def _tesela_cruda(z: int, x: int, y: int, bajar: bool) -> Image.Image | None:
    ruta = _cache(z, x, y)
    if ruta.is_file():
        try:
            return Image.open(ruta).convert("RGB")
        except OSError:
            ruta.unlink(missing_ok=True)
    if not bajar or (z, x, y) in _fallidas:
        return None
    pedido = urllib.request.Request(URL.format(z=z, x=x, y=y), headers={"User-Agent": "PapaField"})
    try:
        with urllib.request.urlopen(pedido, timeout=10) as respuesta:
            datos = respuesta.read()
        imagen = Image.open(io.BytesIO(datos)).convert("RGB")
    except (OSError, urllib.error.URLError):
        with _bloqueo:
            _fallidas.add((z, x, y))
        return None
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(datos)
    return imagen


def _rango(caja: tuple[float, float, float, float], z: int) -> tuple[int, int, int, int, float]:
    lado = 2 * ORIGEN / (2**z)
    limite = 2**z - 1
    x0 = max(0, int(math.floor((caja[0] + ORIGEN) / lado)))
    x1 = min(limite, int(math.floor((caja[2] + ORIGEN) / lado)))
    y0 = max(0, int(math.floor((ORIGEN - caja[3]) / lado)))
    y1 = min(limite, int(math.floor((ORIGEN - caja[1]) / lado)))
    return x0, x1, y0, y1, lado


def componer(caja: tuple[float, float, float, float], ancho: int, alto: int, bajar: bool) -> tuple[Image.Image, bool]:
    """Imagen del mapa base para la caja (Web Mercator). Devuelve también si faltaron teselas."""
    resolucion = (caja[2] - caja[0]) / max(1, ancho)
    z = max(0, min(ZOOM_MAX, int(math.ceil(math.log2(2 * ORIGEN / TAM / max(resolucion, 1e-6))))))
    # En pantallas de mucha resolución la vista pide más teselas que el tope: se baja de zoom
    # (un poco menos nítido) en vez de dejar el fondo vacío, que pasaba al alejarse en la Yoga.
    while True:
        x0, x1, y0, y1, lado = _rango(caja, z)
        if (x1 - x0 + 1) * (y1 - y0 + 1) <= MAX_TESELAS or z == 0:
            break
        z -= 1
    if x1 < x0 or y1 < y0:  # la vista cae entera fuera del mundo: solo el color del fondo
        return Image.new("RGB", (ancho, alto), (16, 22, 18)), False
    lienzo = Image.new("RGB", ((x1 - x0 + 1) * TAM, (y1 - y0 + 1) * TAM), (16, 22, 18))
    faltan = False
    pares = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    if bajar:
        # Las que faltan se bajan de a varias: de a una, una vista nueva tardaba decenas de segundos.
        imagenes = list(_POOL.map(lambda par: tesela(z, par[0], par[1], True), pares))
    else:
        imagenes = [tesela(z, x, y, False) for x, y in pares]
    for (x, y), imagen in zip(pares, imagenes):
        if imagen is None:
            faltan = True
            continue
        lienzo.paste(imagen, ((x - x0) * TAM, (y - y0) * TAM))
    izquierda = (caja[0] + ORIGEN) / lado * TAM - x0 * TAM
    arriba = (ORIGEN - caja[3]) / lado * TAM - y0 * TAM
    derecha = (caja[2] + ORIGEN) / lado * TAM - x0 * TAM
    abajo = (ORIGEN - caja[1]) / lado * TAM - y0 * TAM
    return _recortar(lienzo, (izquierda, arriba, derecha, abajo), ancho, alto), faltan


def _recortar(lienzo: Image.Image, caja: tuple[float, float, float, float], ancho: int, alto: int) -> Image.Image:
    """La parte `caja` (en píxeles del lienzo) llevada a ancho x alto. Si la vista se sale del
    lienzo (alejada hasta pasar el borde del mundo, o por redondeo), lo de afuera queda del color
    del fondo: Pillow rechaza una caja fuera de la imagen ("box offset can't be negative")."""
    izquierda, arriba, derecha, abajo = caja
    if izquierda >= 0 and arriba >= 0 and derecha <= lienzo.width and abajo <= lienzo.height:
        return lienzo.resize((ancho, alto), Image.Resampling.BILINEAR, box=caja)
    fondo = Image.new("RGB", (ancho, alto), (16, 22, 18))
    i0, a0 = max(izquierda, 0.0), max(arriba, 0.0)
    d0, b0 = min(derecha, float(lienzo.width)), min(abajo, float(lienzo.height))
    if d0 - i0 < 1 or b0 - a0 < 1 or derecha <= izquierda or abajo <= arriba:
        return fondo
    escala_x, escala_y = ancho / (derecha - izquierda), alto / (abajo - arriba)
    ancho_parte, alto_parte = max(1, round((d0 - i0) * escala_x)), max(1, round((b0 - a0) * escala_y))
    parte = lienzo.resize((ancho_parte, alto_parte), Image.Resampling.BILINEAR, box=(i0, a0, d0, b0))
    fondo.paste(parte, (round((i0 - izquierda) * escala_x), round((a0 - arriba) * escala_y)))
    return fondo

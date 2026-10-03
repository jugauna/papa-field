"""Prototipo de motor de cosido propio para lotes planos: fotos de dron → ortomosaico RGB.

Mismo enfoque que el modo rápido de PIX4Dfields y que `fast-orthophoto` de OpenDroneMap: se
calcula la posición de cada foto, el suelo se modela como una superficie suave (sin nube densa)
y cada punto del mapa toma el color de la foto más vertical sobre él.

    python coser.py <carpeta_fotos> <salida.tif> [--res 0.0683] [--lado 2000] [--trabajo DIR]

Usa pycolmap (COLMAP) para los puntos en común y la aerotriangulación; corre nativo en Windows
y Mac, sin WSL ni Docker. Es un experimento: todavía no está conectado a Papa Field.
"""

from __future__ import annotations

import argparse
import math
import re
import shutil
import time
from pathlib import Path

import cv2
import numpy as np
import pycolmap
import rasterio
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.windows import Window

NUMERO_RE = re.compile(r"_(\d{4})_D\.JPG$", re.IGNORECASE)


class Reloj:
    def __init__(self) -> None:
        self.inicio = time.monotonic()
        self.marca = self.inicio
        self.etapas: list[tuple[str, float]] = []

    def etapa(self, nombre: str) -> None:
        ahora = time.monotonic()
        self.etapas.append((nombre, ahora - self.marca))
        print(f"  {nombre}: {ahora - self.marca:.1f} s", flush=True)
        self.marca = ahora

    def total(self) -> float:
        return time.monotonic() - self.inicio


# --- posiciones ----------------------------------------------------------------------------


def leer_mrk(carpeta: Path) -> dict[int, tuple[float, float, float]]:
    """Número de foto → (lat, lon, altura elipsoidal) del .MRK de DJI."""
    posiciones: dict[int, tuple[float, float, float]] = {}
    for mrk in carpeta.glob("*.MRK"):
        for linea in mrk.read_text(encoding="latin-1").splitlines():
            campos = linea.split("\t")
            lat = re.search(r"(-?[\d.]+),Lat", linea)
            lon = re.search(r"(-?[\d.]+),Lon", linea)
            alt = re.search(r"(-?[\d.]+),Ellh", linea)
            if campos and campos[0].strip().isdigit() and lat and lon and alt:
                posiciones[int(campos[0])] = (float(lat.group(1)), float(lon.group(1)), float(alt.group(1)))
    return posiciones


def epsg_utm(lat: float, lon: float) -> int:
    zona = int((lon + 180) // 6) + 1
    return (32700 if lat < 0 else 32600) + zona


# --- aerotriangulación ---------------------------------------------------------------------


def triangular(fotos: Path, nombres: list[str], trabajo: Path, lado: int, reloj: Reloj, puntos: int = 8000, vecinas: int = 20) -> pycolmap.Reconstruction:
    base = trabajo / "base.db"
    if base.exists():
        base.unlink()
    sift = pycolmap.SiftExtractionOptions()
    sift.max_image_size = lado
    sift.max_num_features = puntos
    lector = pycolmap.ImageReaderOptions()
    pycolmap.extract_features(
        str(base),
        str(fotos),
        image_names=nombres,
        camera_mode=pycolmap.CameraMode.SINGLE,
        camera_model="OPENCV",
        reader_options=lector,
        sift_options=sift,
    )
    reloj.etapa("puntos SIFT")
    cercanas = pycolmap.SpatialMatchingOptions()
    cercanas.max_num_neighbors = vecinas
    cercanas.ignore_z = True
    pycolmap.match_spatial(str(base), matching_options=cercanas)
    reloj.etapa("pares por GPS")
    opciones = pycolmap.IncrementalPipelineOptions()
    opciones.use_prior_position = True
    opciones.multiple_models = False
    salida = trabajo / "sfm"
    if salida.exists():
        shutil.rmtree(salida)
    salida.mkdir(parents=True)
    modelos = pycolmap.incremental_mapping(str(base), str(fotos), str(salida), options=opciones)
    reloj.etapa("aerotriangulación")
    if not modelos:
        raise SystemExit("No se pudo armar la aerotriangulación (pocos puntos en común).")
    return max(modelos.values(), key=lambda r: r.num_reg_images())


def cam_desde_mundo(imagen) -> pycolmap.Rigid3d:
    valor = imagen.cam_from_world
    return valor() if callable(valor) else valor


def georreferenciar(rec: pycolmap.Reconstruction, posiciones, epsg: int, reloj: Reloj):
    """Lleva el modelo a UTM (con un origen local para no perder precisión) usando el .MRK."""
    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    nombres, destinos = [], []
    for imagen in rec.images.values():
        m = NUMERO_RE.search(imagen.name)
        if not m or int(m.group(1)) not in posiciones:
            continue
        lat, lon, alt = posiciones[int(m.group(1))]
        este, norte = a_utm.transform(lon, lat)
        nombres.append(imagen.name)
        destinos.append((este, norte, alt))
    destinos = np.array(destinos, dtype=np.float64)
    origen = np.array([destinos[:, 0].mean(), destinos[:, 1].mean(), 0.0])
    ransac = pycolmap.RANSACOptions()
    ransac.max_error = 3.0  # metros: el .MRK de este vuelo no tiene RTK fijo
    sim = pycolmap.align_reconstruction_to_locations(rec, nombres, destinos - origen, 3, ransac)
    if sim is None:
        raise SystemExit("No se pudo ubicar el modelo con las posiciones del .MRK.")
    rec.transform(sim)
    reloj.etapa(f"georreferencia ({len(nombres)} fotos con posición, escala {sim.scale:.3f})")
    return origen


# --- suelo ---------------------------------------------------------------------------------


def modelar_suelo(rec: pycolmap.Reconstruction, celda: float, reloj: Reloj):
    """Superficie suave: mediana de alturas por celda, huecos rellenados y suavizada."""
    puntos = np.array([p.xyz for p in rec.points3D.values() if p.track.length() >= 3], dtype=np.float64)
    x0, y0 = puntos[:, 0].min() - 20, puntos[:, 1].min() - 20
    x1, y1 = puntos[:, 0].max() + 20, puntos[:, 1].max() + 20
    ancho, alto = int(math.ceil((x1 - x0) / celda)), int(math.ceil((y1 - y0) / celda))
    col = ((puntos[:, 0] - x0) / celda).astype(int)
    fila = ((y1 - puntos[:, 1]) / celda).astype(int)
    alturas = np.full((alto, ancho), np.nan)
    orden = np.lexsort((puntos[:, 2], fila * ancho + col))
    claves = (fila * ancho + col)[orden]
    zs = puntos[orden, 2]
    unicas, inicio, cuenta = np.unique(claves, return_index=True, return_counts=True)
    medianas = np.array([zs[i + c // 2] for i, c in zip(inicio, cuenta)])
    alturas.flat[unicas] = medianas
    # Rellenar huecos con la vecina más cercana (por dilatación) y suavizar.
    faltan = np.isnan(alturas)
    if faltan.all():
        raise SystemExit("Sin puntos para modelar el suelo.")
    relleno = alturas.copy()
    while np.isnan(relleno).any():
        tmp = np.where(np.isnan(relleno), -1e9, relleno).astype(np.float32)
        dil = cv2.dilate(tmp, np.ones((3, 3), np.uint8))
        nuevos = np.isnan(relleno) & (dil > -1e8)
        relleno[nuevos] = dil[nuevos]
    suelo = cv2.GaussianBlur(relleno.astype(np.float32), (0, 0), sigmaX=2.0)
    reloj.etapa(f"suelo ({len(puntos)} puntos, grilla {ancho}x{alto} de {celda} m)")
    return suelo, (x0, y1, celda)


def altura(suelo, geo, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    x0, y1, celda = geo
    mx = ((xs - x0) / celda - 0.5).astype(np.float32)
    my = ((y1 - ys) / celda - 0.5).astype(np.float32)
    return cv2.remap(suelo, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


# --- ortomosaico ---------------------------------------------------------------------------


def ortomosaico(rec, fotos: Path, suelo, geo, origen, epsg: int, res: float, salida: Path, reloj: Reloj) -> None:
    imagenes = sorted(rec.images.values(), key=lambda im: im.name)
    centros = np.array([im.projection_center() for im in imagenes])
    puntos = np.array([p.xyz for p in rec.points3D.values() if p.track.length() >= 3])
    x0, y0 = puntos[:, 0].min(), puntos[:, 1].min()
    x1, y1 = puntos[:, 0].max(), puntos[:, 1].max()
    ancho, alto = int(math.ceil((x1 - x0) / res)), int(math.ceil((y1 - y0) / res))

    # A qué foto le toca cada lugar: la de centro más cercano (la más vertical), en grilla gruesa.
    gruesa = 0.5
    ga, gh = int(math.ceil((x1 - x0) / gruesa)), int(math.ceil((y1 - y0) / gruesa))
    asignada = np.empty((gh, ga), dtype=np.int16)
    gx = x0 + (np.arange(ga) + 0.5) * gruesa
    for fila in range(gh):
        gy = y1 - (fila + 0.5) * gruesa
        d = (gx[:, None] - centros[None, :, 0]) ** 2 + (gy - centros[None, :, 1]) ** 2
        asignada[fila] = d.argmin(axis=1)
    reloj.etapa(f"reparto entre fotos (grilla {ga}x{gh})")

    perfil = dict(
        driver="GTiff", width=ancho, height=alto, count=4, dtype="uint8", crs=f"EPSG:{epsg}",
        transform=from_origin(origen[0] + x0, origen[1] + y1, res, res),
        tiled=True, blockxsize=512, blockysize=512, compress="deflate", photometric="rgb", BIGTIFF="IF_SAFER",
    )
    escala = gruesa / res
    with rasterio.open(salida, "w+", **perfil) as destino:
        for indice, imagen in enumerate(imagenes):
            filas, cols = np.nonzero(asignada == indice)
            if filas.size == 0:
                continue
            c0, c1 = int(cols.min() * escala), int(math.ceil((cols.max() + 1) * escala))
            f0, f1 = int(filas.min() * escala), int(math.ceil((filas.max() + 1) * escala))
            c1, f1 = min(c1, ancho), min(f1, alto)
            ventana = Window(c0, f0, c1 - c0, f1 - f0)
            xs = x0 + (np.arange(c0, c1) + 0.5) * res
            ys = y1 - (np.arange(f0, f1) + 0.5) * res
            mx, my = np.meshgrid(xs, ys)
            mz = altura(suelo, geo, mx, my)
            mio = asignada[np.minimum((np.arange(f0, f1) / escala).astype(int), gh - 1)][
                :, np.minimum((np.arange(c0, c1) / escala).astype(int), ga - 1)
            ] == indice
            mundo = np.stack([mx[mio], my[mio], mz[mio]], axis=1)
            pose = cam_desde_mundo(imagen)
            enc = (pose.rotation.matrix() @ mundo.T).T + pose.translation
            delante = enc[:, 2] > 0
            camara = rec.cameras[imagen.camera_id]
            pix = np.full((len(enc), 2), -1.0)
            pix[delante] = camara.img_from_cam(enc[delante])
            foto = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_COLOR)
            mapa_x = np.full(mio.shape, -1, np.float32)
            mapa_y = np.full(mio.shape, -1, np.float32)
            mapa_x[mio], mapa_y[mio] = pix[:, 0] - 0.5, pix[:, 1] - 0.5
            color = cv2.remap(foto, mapa_x, mapa_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            dentro = mio & (mapa_x >= 0) & (mapa_y >= 0) & (mapa_x < foto.shape[1] - 1) & (mapa_y < foto.shape[0] - 1)
            actual = destino.read(window=ventana)
            for banda, canal in ((0, 2), (1, 1), (2, 0)):
                actual[banda][dentro] = color[..., canal][dentro]
            actual[3][dentro] = 255
            destino.write(actual, window=ventana)
        reloj.etapa(f"ortomosaico {ancho}x{alto} a {res * 100:.1f} cm")
        destino.build_overviews([2, 4, 8, 16, 32], Resampling.average)
        reloj.etapa("pirámides")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("fotos", type=Path)
    parser.add_argument("salida", type=Path)
    parser.add_argument("--res", type=float, default=0.0683)
    parser.add_argument("--lado", type=int, default=2000)
    parser.add_argument("--trabajo", type=Path, default=None)
    parser.add_argument("--reusar", action="store_true", help="usar la aerotriangulación guardada en trabajo/sfm/0")
    parser.add_argument("--puntos", type=int, default=8000, help="puntos SIFT por foto")
    parser.add_argument("--vecinas", type=int, default=20, help="fotos vecinas (por GPS) con las que se compara cada una")
    args = parser.parse_args()
    trabajo = args.trabajo or args.salida.parent / "trabajo"
    trabajo.mkdir(parents=True, exist_ok=True)
    nombres = sorted(p.name for p in args.fotos.iterdir() if p.name.upper().endswith("_D.JPG"))
    posiciones = leer_mrk(args.fotos)
    print(f"{len(nombres)} fotos RGB, {len(posiciones)} posiciones en el .MRK", flush=True)
    lat, lon, _ = next(iter(posiciones.values()))
    epsg = epsg_utm(lat, lon)
    reloj = Reloj()
    guardada = trabajo / "sfm" / "0"
    if args.reusar and guardada.is_dir():
        rec = pycolmap.Reconstruction(str(guardada))
        reloj.etapa("aerotriangulación guardada")
    else:
        rec = triangular(args.fotos, nombres, trabajo, args.lado, reloj, args.puntos, args.vecinas)
    print(f"  fotos ubicadas: {rec.num_reg_images()} de {len(nombres)} · puntos: {rec.num_points3D()}", flush=True)
    origen = georreferenciar(rec, posiciones, epsg, reloj)
    suelo, geo = modelar_suelo(rec, 5.0, reloj)
    ortomosaico(rec, args.fotos, suelo, geo, origen, epsg, args.res, args.salida, reloj)
    print(f"Listo en {reloj.total():.0f} s: {args.salida}", flush=True)


if __name__ == "__main__":
    main()

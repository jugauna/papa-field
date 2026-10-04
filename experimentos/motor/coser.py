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
import os
import re
import shutil
import time
from pathlib import Path

import cv2
import numpy as np
import pycolmap
import rasterio
from pyproj import Transformer
from rasterio.enums import ColorInterp, Resampling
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


def escribir_posiciones(base: Path, posiciones, epsg: int, origen: np.ndarray, reloj: Reloj,
                        sigma_xy: float = 2.0, sigma_z: float = 3.0) -> None:
    """El GPS de cada foto como restricción del ajuste, en metros locales (UTM menos un origen) y
    con su precisión. COLMAP las lee del EXIF en grados y sin precisión, y así no las usa: el
    modelo quedaba abombado (alturas de cámara 30 m fuera del GPS)."""
    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    covarianza = np.diag([sigma_xy**2, sigma_xy**2, sigma_z**2])
    db = pycolmap.Database(str(base))
    db.clear_pose_priors()  # las que COLMAP leyó del EXIF (grados, sin precisión)
    escritas = 0
    for imagen in db.read_all_images():
        m = NUMERO_RE.search(imagen.name)
        if not m or int(m.group(1)) not in posiciones:
            continue
        lat, lon, alt = posiciones[int(m.group(1))]
        este, norte = a_utm.transform(lon, lat)
        previa = pycolmap.PosePrior(
            np.array([este - origen[0], norte - origen[1], alt - origen[2]]),
            covarianza,
            pycolmap.PosePriorCoordinateSystem.CARTESIAN,
        )
        db.write_pose_prior(imagen.image_id, previa)
        escritas += 1
    db.close()
    reloj.etapa(f"GPS como restricción ({escritas} fotos, ±{sigma_xy:.0f} m horizontal, ±{sigma_z:.0f} m altura)")


def origen_local(posiciones, epsg: int) -> np.ndarray:
    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    puntos = np.array([(*a_utm.transform(lon, lat), alt) for lat, lon, alt in posiciones.values()])
    return np.array([puntos[:, 0].mean(), puntos[:, 1].mean(), 0.0])


def comparar_flann(base: Path, trabajo: Path, posiciones, epsg: int, vecinas: int, reloj: Reloj) -> None:
    """Pares de puntos entre cada foto y sus `vecinas` más cercanas por GPS, con FLANN de OpenCV
    (búsqueda aproximada, en varios hilos). COLMAP después los verifica geométricamente."""
    from concurrent.futures import ThreadPoolExecutor

    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    db = pycolmap.Database(str(base))
    imagenes = db.read_all_images()
    ids, xy = [], []
    for imagen in imagenes:
        m = NUMERO_RE.search(imagen.name)
        if not m or int(m.group(1)) not in posiciones:
            continue
        lat, lon, _alt = posiciones[int(m.group(1))]
        ids.append(imagen.image_id)
        xy.append(a_utm.transform(lon, lat))
    xy = np.array(xy)
    pares = set()
    for i in range(len(ids)):
        cercanas = np.argsort(((xy - xy[i]) ** 2).sum(axis=1))[1 : vecinas + 1]
        for j in cercanas:
            pares.add((min(ids[i], ids[j]), max(ids[i], ids[j])))
    descriptores = {i: db.read_descriptors(i).astype(np.float32) for i in ids}

    def comparar(par):
        a, b = par
        da, dbb = descriptores[a], descriptores[b]
        if len(da) < 2 or len(dbb) < 2:
            return par, np.empty((0, 2), np.uint32)
        buscador = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=48))
        candidatos = buscador.knnMatch(da, dbb, k=2)
        buenos = [(m.queryIdx, m.trainIdx) for m, n in (c for c in candidatos if len(c) == 2) if m.distance < 0.8 * n.distance]
        return par, np.array(buenos, dtype=np.uint32).reshape(-1, 2)

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as hilos:
        resultados = list(hilos.map(comparar, sorted(pares)))
    nombres = {imagen.image_id: imagen.name for imagen in imagenes}
    for (a, b), coincidencias in resultados:
        if len(coincidencias):
            db.write_matches(a, b, coincidencias)
    db.close()
    lista = trabajo / "pares.txt"
    lista.write_text("".join(f"{nombres[a]} {nombres[b]}\n" for (a, b), _ in resultados), encoding="utf-8")
    reloj.etapa(f"pares con FLANN ({len(pares)} pares)")
    pycolmap.verify_matches(str(base), str(lista))
    reloj.etapa("pares verificados")


def triangular(fotos: Path, nombres: list[str], trabajo: Path, lado: int, reloj: Reloj, puntos: int = 8000, vecinas: int = 20,
               posiciones=None, epsg: int = 0, flann: bool = True, calibracion=None) -> pycolmap.Reconstruction:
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
    if posiciones:
        escribir_posiciones(base, posiciones, epsg, origen_local(posiciones, epsg), reloj)
    if calibracion:
        usar_calibracion(base, calibracion["params"], reloj)
    if flann and posiciones:
        comparar_flann(base, trabajo, posiciones, epsg, vecinas, reloj)
    else:
        cercanas = pycolmap.SpatialMatchingOptions()
        cercanas.max_num_neighbors = vecinas
        cercanas.ignore_z = True
        pycolmap.match_spatial(str(base), matching_options=cercanas)
        reloj.etapa("pares por GPS")
    opciones = pycolmap.IncrementalPipelineOptions()
    opciones.use_prior_position = True
    opciones.multiple_models = False
    # Menos reajustes globales: con fotos en grilla y GPS, el modelo no se deforma entre ajustes.
    opciones.ba_global_frames_ratio = 1.4
    opciones.ba_global_points_ratio = 1.4
    opciones.ba_global_max_num_iterations = 25
    if calibracion:
        # Con la lente ya calibrada no se reajusta: el modelo no se arquea y hay menos que calcular.
        opciones.ba_refine_focal_length = False
        opciones.ba_refine_extra_params = False
    salida = trabajo / "sfm"
    if salida.exists():
        shutil.rmtree(salida)
    salida.mkdir(parents=True)
    modelos = pycolmap.incremental_mapping(str(base), str(fotos), str(salida), options=opciones)
    reloj.etapa("aerotriangulación")
    if not modelos:
        raise SystemExit("No se pudo armar la aerotriangulación (pocos puntos en común).")
    return max(modelos.values(), key=lambda r: r.num_reg_images())


CALIBRACIONES = Path.home() / "AppData" / "Local" / "PapaMotor" / "calibraciones.json"


def clave_camara(fotos: Path, nombre: str) -> str:
    """Modelo de cámara y tamaño de foto, del EXIF: la calibración de la lente vale para todos
    los vuelos de ese dron."""
    from PIL import Image

    with Image.open(fotos / nombre) as foto:
        exif = foto.getexif()
        return f"{exif.get(0x010F, '')} {exif.get(0x0110, '')} {foto.width}x{foto.height}".strip()


def leer_calibracion(clave: str):
    import json

    try:
        return json.loads(CALIBRACIONES.read_text(encoding="utf-8")).get(clave)
    except (OSError, ValueError):
        return None


def guardar_calibracion(clave: str, rec: pycolmap.Reconstruction) -> None:
    import json

    try:
        datos = json.loads(CALIBRACIONES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    camara = next(iter(rec.cameras.values()))
    datos[clave] = {"modelo": str(camara.model.name), "params": [float(v) for v in camara.params]}
    CALIBRACIONES.parent.mkdir(parents=True, exist_ok=True)
    CALIBRACIONES.write_text(json.dumps(datos, indent=2), encoding="utf-8")


def usar_calibracion(base: Path, params, reloj: Reloj) -> None:
    db = pycolmap.Database(str(base))
    for camara in db.read_all_cameras():
        camara.params = np.array(params)
        db.update_camera(camara)
    db.close()
    reloj.etapa("lente calibrada de vuelos anteriores")


def ajustar_con_gps(rec: pycolmap.Reconstruction, base: Path, reloj: Reloj, vueltas: int = 2) -> None:
    """Ajuste global final con el GPS de cada foto como restricción fuerte. En un vuelo largo y
    angosto el modelo incremental se arquea (en 2 RUTA, 90 m de altura en la punta): con todas
    las fotos atadas a su GPS, la curvatura se corrige y la lente se recalibra."""
    db = pycolmap.Database(str(base))
    previas = {}
    for imagen_id in rec.reg_image_ids():
        if db.exists_pose_prior(imagen_id):
            previas[imagen_id] = db.read_pose_prior(imagen_id)
    db.close()
    if len(previas) < 3:
        return
    opciones = pycolmap.BundleAdjustmentOptions()
    opciones.refine_focal_length = True
    opciones.refine_extra_params = True
    opciones.refine_principal_point = False
    opciones.solver_options.max_num_iterations = 50
    previo = pycolmap.PosePriorBundleAdjustmentOptions()
    previo.use_robust_loss_on_prior_position = False
    for vuelta in range(vueltas):
        config = pycolmap.BundleAdjustmentConfig()
        for imagen_id in rec.reg_image_ids():
            config.add_image(imagen_id)
        ajustador = pycolmap.create_pose_prior_bundle_adjuster(opciones, previo, config, previas, rec)
        ajustador.solve()
        rec.filter_all_points3D(4.0, 1.5) if hasattr(rec, "filter_all_points3D") else None
    reloj.etapa(f"ajuste global con GPS ({len(previas)} fotos, {vueltas} vueltas)")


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


def proyectar(rec, imagen, mundo: np.ndarray, margen: float = 0.0):
    """Puntos del mundo (N, 3) → píxeles de la foto (N, 2) y si caen adentro de la foto."""
    camara = rec.cameras[imagen.camera_id]
    pose = cam_desde_mundo(imagen)
    enc = (pose.rotation.matrix() @ mundo.T).T + pose.translation
    delante = enc[:, 2] > 0
    pix = np.full((len(enc), 2), -1.0)
    if delante.any():
        pix[delante] = camara.img_from_cam(enc[delante])
    mx, my = camara.width * margen, camara.height * margen
    dentro = (
        delante
        & (pix[:, 0] >= mx)
        & (pix[:, 1] >= my)
        & (pix[:, 0] < camara.width - 1 - mx)
        & (pix[:, 1] < camara.height - 1 - my)
    )
    return pix, dentro


def repartir(rec, imagenes, suelo, geo, caja, gruesa: float, reloj: Reloj):
    """Cada lugar va a la foto más vertical **entre las que lo ven**: así no quedan huecos en los
    bordes. Lo que ninguna foto ve queda en -1 (transparente). Devuelve también, por foto, los
    lugares que ve y dónde caen en la foto (para igualar el brillo)."""
    x0, y0, x1, y1 = caja
    ga, gh = int(math.ceil((x1 - x0) / gruesa)), int(math.ceil((y1 - y0) / gruesa))
    mejor = np.full((gh, ga), np.inf, np.float32)
    asignada = np.full((gh, ga), -1, np.int16)
    suelo_medio = float(np.median(suelo))
    vistas: list[tuple[np.ndarray, np.ndarray]] = []
    for indice, imagen in enumerate(imagenes):
        camara = rec.cameras[imagen.camera_id]
        centro = imagen.projection_center()
        altura_vuelo = max(10.0, centro[2] - suelo_medio)
        radio = 1.3 * altura_vuelo * max(camara.width, camara.height) / (2 * camara.focal_length_x)
        c0 = max(0, int((centro[0] - radio - x0) / gruesa))
        c1 = min(ga, int((centro[0] + radio - x0) / gruesa) + 1)
        f0 = max(0, int((y1 - (centro[1] + radio)) / gruesa))
        f1 = min(gh, int((y1 - (centro[1] - radio)) / gruesa) + 1)
        if c0 >= c1 or f0 >= f1:
            vistas.append((np.empty(0, np.int64), np.empty((0, 2))))
            continue
        xs = x0 + (np.arange(c0, c1) + 0.5) * gruesa
        ys = y1 - (np.arange(f0, f1) + 0.5) * gruesa
        mx, my = np.meshgrid(xs, ys)
        mz = altura(suelo, geo, mx, my)
        pix, dentro = proyectar(rec, imagen, np.stack([mx.ravel(), my.ravel(), mz.ravel()], axis=1), margen=0.01)
        dentro = dentro.reshape(mx.shape)
        d = ((mx - centro[0]) ** 2 + (my - centro[1]) ** 2).astype(np.float32)
        ventana_mejor = mejor[f0:f1, c0:c1]
        ventana_asignada = asignada[f0:f1, c0:c1]
        # Solo vista casi vertical: más de ~35° de costado deforma y deja bordes serruchados.
        dentro &= d < (0.7 * altura_vuelo) ** 2
        gana = dentro & (d < ventana_mejor)
        ventana_mejor[gana] = d[gana]
        ventana_asignada[gana] = indice
        filas, cols = np.nonzero(dentro)
        vistas.append(((filas + f0) * ga + (cols + c0), pix.reshape(mx.shape + (2,))[dentro]))
    sin_foto = (asignada < 0).mean() * 100
    reloj.etapa(f"reparto entre fotos que ven cada lugar (grilla {ga}x{gh}, sin foto: {sin_foto:.0f} %)")
    return asignada, vistas, (ga, gh)


def viñeteo(fotos: Path, imagenes, reloj: Reloj) -> np.ndarray:
    """Cuánto oscurece la lente hacia las esquinas: el promedio de todas las fotos, suavizado.
    El suelo cambia de foto a foto y se compensa; lo que queda es la caída de la lente."""
    suma = None
    for imagen in imagenes:
        chica = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_REDUCED_COLOR_8).astype(np.float32)
        suma = chica if suma is None else suma + chica
    promedio = cv2.GaussianBlur(suma / len(imagenes), (0, 0), sigmaX=suma.shape[1] / 20)
    alto, ancho = promedio.shape[:2]
    centro = promedio[alto * 2 // 5 : alto * 3 // 5, ancho * 2 // 5 : ancho * 3 // 5].mean(axis=(0, 1))
    plano = np.clip(promedio / centro, 0.4, 1.2)
    reloj.etapa(f"viñeteo de la lente (esquinas al {plano[:alto // 10, :ancho // 10].mean() * 100:.0f} % del centro)")
    return plano  # BGR, a 1/8 de la foto


def igualar_brillo(fotos: Path, imagenes, vistas, reloj: Reloj, plano: np.ndarray, paso: int = 4) -> np.ndarray:
    """Ganancia por foto y por canal para que las fotos coincidan donde se superponen
    (mínimos cuadrados sobre el logaritmo de los colores, tirando suavemente hacia 1)."""
    muestras: dict[int, list[tuple[int, np.ndarray]]] = {}
    for indice, imagen in enumerate(imagenes):
        celdas, pix = vistas[indice]
        if len(celdas) == 0:
            continue
        elegidas = celdas % paso == 0  # una de cada `paso` celdas, la misma para todas las fotos
        celdas, pix = celdas[elegidas], pix[elegidas]
        chica = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_REDUCED_COLOR_8)
        chica = cv2.blur(chica, (5, 5)).astype(np.float32) / cv2.resize(plano, (chica.shape[1], chica.shape[0]))
        u = np.clip((pix[:, 0] / 8).astype(int), 0, chica.shape[1] - 1)
        v = np.clip((pix[:, 1] / 8).astype(int), 0, chica.shape[0] - 1)
        colores = chica[v, u][:, ::-1] + 1.0  # BGR → RGB, sin ceros para el logaritmo
        for celda, color in zip(celdas.tolist(), np.log(colores)):
            muestras.setdefault(celda, []).append((indice, color))
    pares: dict[tuple[int, int], list] = {}
    for lista in muestras.values():
        for i in range(len(lista)):
            for j in range(i + 1, len(lista)):
                (a, ca), (b, cb) = lista[i], lista[j]
                if a > b:
                    (a, ca), (b, cb) = (b, cb), (a, ca)
                acumulado = pares.setdefault((a, b), [np.zeros(3), 0])
                acumulado[0] += ca - cb
                acumulado[1] += 1
    n = len(imagenes)
    filas, valores, pesos = [], [], []
    for (a, b), (suma, cuenta) in pares.items():
        if cuenta < 20:
            continue
        fila = np.zeros(n)
        fila[a], fila[b] = 1.0, -1.0
        filas.append(fila)
        # g_a · c_a = g_b · c_b  →  log g_a − log g_b = log c_b − log c_a = −(suma / cuenta)
        valores.append(-suma / cuenta)
        pesos.append(math.sqrt(cuenta))
    if not filas:
        return np.ones((n, 3))
    pesos = np.array(pesos)
    previo = math.sqrt(pesos.mean()) * 1.0  # tira hacia 1: que no se acumule de foto en foto
    A = np.vstack([np.array(filas) * pesos[:, None], np.eye(n) * previo])
    B = np.vstack([np.array(valores) * pesos[:, None], np.zeros((n, 3))])
    log_ganancia, *_ = np.linalg.lstsq(A, B, rcond=None)
    ganancia = np.clip(np.exp(log_ganancia), 0.7, 1.4)
    reloj.etapa(f"brillo igualado ({len(filas)} pares de fotos; ganancias {ganancia.min():.2f} a {ganancia.max():.2f})")
    return ganancia


def pintar_fundido(rec, fotos: Path, imagenes, asignada, vistas, ganancia, plano, suelo, geo, caja, gruesa, res, perfil, salida: Path, trabajo: Path, reloj: Reloj, fundido_m: float = 3.0) -> None:
    """Cada foto pinta su zona con peso 1 y sigue fundido_m metros dentro de las vecinas con un
    peso que baja hasta 0: las costuras quedan como transiciones suaves y no como cortes."""
    x0, y0, x1, y1 = caja
    gh, ga = asignada.shape
    ancho, alto = perfil["width"], perfil["height"]
    escala = gruesa / res
    margen = int(math.ceil(fundido_m / gruesa))
    suma = np.lib.format.open_memmap(trabajo / "suma.npy", mode="w+", dtype=np.float32, shape=(3, alto, ancho))
    peso_total = np.lib.format.open_memmap(trabajo / "peso.npy", mode="w+", dtype=np.float32, shape=(alto, ancho))
    plano_completo = None
    for indice, imagen in enumerate(imagenes):
        filas, cols = np.nonzero(asignada == indice)
        if filas.size == 0:
            continue
        # Ventana gruesa: la zona de la foto más el margen de fundido.
        gf0, gf1 = max(0, filas.min() - margen), min(gh, filas.max() + 1 + margen)
        gc0, gc1 = max(0, cols.min() - margen), min(ga, cols.max() + 1 + margen)
        propia = (asignada[gf0:gf1, gc0:gc1] == indice).astype(np.uint8)
        distancia = cv2.distanceTransform(1 - propia, cv2.DIST_L2, 5) * gruesa  # metros fuera de su zona
        peso_grueso = np.clip(1.0 - distancia / fundido_m, 0.0, 1.0).astype(np.float32)
        visibles = np.zeros((gh, ga), bool).ravel()
        visibles[vistas[indice][0]] = True
        peso_grueso *= visibles.reshape(gh, ga)[gf0:gf1, gc0:gc1]
        if not peso_grueso.any():
            continue
        c0, c1 = int(gc0 * escala), min(ancho, int(math.ceil(gc1 * escala)))
        f0, f1 = int(gf0 * escala), min(alto, int(math.ceil(gf1 * escala)))
        # Peso a resolución final (interpolado) y solo donde vale algo.
        peso = cv2.resize(peso_grueso, (c1 - c0, f1 - f0), interpolation=cv2.INTER_LINEAR)
        usar = peso > 0.001
        if not usar.any():
            continue
        xs = x0 + (np.arange(c0, c1) + 0.5) * res
        ys = y1 - (np.arange(f0, f1) + 0.5) * res
        mx, my = np.meshgrid(xs, ys)
        mz = altura(suelo, geo, mx, my)
        pix, dentro_foto = proyectar(rec, imagen, np.stack([mx[usar], my[usar], mz[usar]], axis=1))
        foto = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_COLOR)
        if plano_completo is None or plano_completo.shape[:2] != foto.shape[:2]:
            plano_completo = cv2.resize(plano, (foto.shape[1], foto.shape[0]), interpolation=cv2.INTER_LINEAR)
        foto = np.clip(foto.astype(np.float32) / plano_completo, 0, 255)
        mapa_x = np.full(usar.shape, -1, np.float32)
        mapa_y = np.full(usar.shape, -1, np.float32)
        mapa_x[usar], mapa_y[usar] = pix[:, 0] - 0.5, pix[:, 1] - 0.5
        color = cv2.remap(foto, mapa_x, mapa_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        valido = np.zeros(usar.shape, bool)
        valido[usar] = dentro_foto
        w = np.where(valido, peso, 0.0).astype(np.float32)
        for banda, canal in ((0, 2), (1, 1), (2, 0)):
            suma[banda, f0:f1, c0:c1] += color[..., canal] * ganancia[indice, banda] * w
        peso_total[f0:f1, c0:c1] += w
    reloj.etapa(f"fotos fundidas en las costuras ({fundido_m:.0f} m)")

    with rasterio.open(salida, "w", **perfil) as destino:
        destino.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
        bloque = 2048
        for f0 in range(0, alto, bloque):
            f1 = min(alto, f0 + bloque)
            w = np.asarray(peso_total[f0:f1])
            hay = w > 0.01
            datos = np.zeros((4, f1 - f0, ancho), np.uint8)
            for banda in range(3):
                datos[banda][hay] = np.clip(np.asarray(suma[banda, f0:f1])[hay] / w[hay], 0, 255).astype(np.uint8)
            datos[3][hay] = 255
            destino.write(datos, window=Window(0, f0, ancho, f1 - f0))
        reloj.etapa(f"ortomosaico {ancho}x{alto} a {res * 100:.1f} cm")
        destino.build_overviews([2, 4, 8, 16, 32], Resampling.average)
        reloj.etapa("pirámides")
    del suma, peso_total
    for nombre in ("suma.npy", "peso.npy"):
        try:
            (trabajo / nombre).unlink(missing_ok=True)
        except PermissionError:
            pass  # Windows lo libera al terminar; se pisa en la próxima corrida


def ortomosaico(rec, fotos: Path, suelo, geo, origen, epsg: int, res: float, salida: Path, reloj: Reloj, trabajo: Path, fundir: bool = True) -> None:
    imagenes = sorted(rec.images.values(), key=lambda im: im.name)
    puntos = np.array([p.xyz for p in rec.points3D.values() if p.track.length() >= 3])
    x0, y0 = puntos[:, 0].min(), puntos[:, 1].min()
    x1, y1 = puntos[:, 0].max(), puntos[:, 1].max()
    ancho, alto = int(math.ceil((x1 - x0) / res)), int(math.ceil((y1 - y0) / res))
    gruesa = 0.5
    asignada, vistas, (ga, gh) = repartir(rec, imagenes, suelo, geo, (x0, y0, x1, y1), gruesa, reloj)
    plano = viñeteo(fotos, imagenes, reloj)
    ganancia = igualar_brillo(fotos, imagenes, vistas, reloj, plano)

    perfil = dict(
        driver="GTiff", width=ancho, height=alto, count=4, dtype="uint8", crs=f"EPSG:{epsg}",
        transform=from_origin(origen[0] + x0, origen[1] + y1, res, res),
        tiled=True, blockxsize=512, blockysize=512, compress="deflate", photometric="rgb", BIGTIFF="IF_SAFER",
    )
    if fundir:
        pintar_fundido(rec, fotos, imagenes, asignada, vistas, ganancia, plano, suelo, geo, (x0, y0, x1, y1), gruesa, res, perfil, salida, trabajo, reloj)
        return
    escala = gruesa / res
    plano_completo = None
    with rasterio.open(salida, "w+", **perfil) as destino:
        # La cuarta banda es transparencia (alfa), como en OpenDroneMap: sin esto la app la toma
        # como imagen opaca y lo que no tiene foto se ve negro.
        destino.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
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
            pix, dentro_foto = proyectar(rec, imagen, np.stack([mx[mio], my[mio], mz[mio]], axis=1))
            foto = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_COLOR)
            if plano_completo is None or plano_completo.shape[:2] != foto.shape[:2]:
                plano_completo = cv2.resize(plano, (foto.shape[1], foto.shape[0]), interpolation=cv2.INTER_LINEAR)
            foto = np.clip(foto.astype(np.float32) / plano_completo, 0, 255).astype(np.uint8)
            mapa_x = np.full(mio.shape, -1, np.float32)
            mapa_y = np.full(mio.shape, -1, np.float32)
            mapa_x[mio], mapa_y[mio] = pix[:, 0] - 0.5, pix[:, 1] - 0.5
            color = cv2.remap(foto, mapa_x, mapa_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            dentro = np.zeros(mio.shape, bool)
            dentro[mio] = dentro_foto
            actual = destino.read(window=ventana)
            for banda, canal in ((0, 2), (1, 1), (2, 0)):
                corregido = np.clip(color[..., canal].astype(np.float32) * ganancia[indice, banda], 0, 255)
                actual[banda][dentro] = corregido.astype(np.uint8)[dentro]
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
    parser.add_argument("--sin-fundir", action="store_true", help="cortar las costuras en vez de fundirlas")
    parser.add_argument("--reusar", action="store_true", help="usar la aerotriangulación guardada en trabajo/sfm/0")
    parser.add_argument("--comparador-colmap", action="store_true", help="usar el comparador de COLMAP en vez de FLANN")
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
        clave = clave_camara(args.fotos, nombres[0])
        calibracion = leer_calibracion(clave)
        print(f"  cámara: {clave} · {'calibración guardada' if calibracion else 'sin calibrar todavía'}", flush=True)
        rec = triangular(args.fotos, nombres, trabajo, args.lado, reloj, args.puntos, args.vecinas,
                         posiciones=posiciones, epsg=epsg, flann=not args.comparador_colmap, calibracion=calibracion)
        ajustar_con_gps(rec, trabajo / "base.db", reloj, vueltas=1 if calibracion else 2)
        guardar_calibracion(clave, rec)
        rec.write(str(guardada))  # --reusar arranca del modelo ya ajustado
    print(f"  fotos ubicadas: {rec.num_reg_images()} de {len(nombres)} · puntos: {rec.num_points3D()}", flush=True)
    origen = georreferenciar(rec, posiciones, epsg, reloj)
    suelo, geo = modelar_suelo(rec, 5.0, reloj)
    ortomosaico(rec, args.fotos, suelo, geo, origen, epsg, args.res, args.salida, reloj, trabajo, fundir=not args.sin_fundir)
    print(f"Listo en {reloj.total():.0f} s: {args.salida}", flush=True)


if __name__ == "__main__":
    main()

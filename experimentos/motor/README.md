# Motor de cosido propio (prototipo de Surco)

Prototipo para reemplazar a OpenDroneMap en WSL por un motor que corra nativo en Windows y Mac,
dentro de Papa Field, sin instalar nada aparte. Mismo enfoque que el modo rápido de PIX4Dfields:
aerotriangulación con COLMAP (`pycolmap`) y suelo suave en vez de nube densa.

Ya está en la app desde la 0.7.0 como **Surco** (`src/papa_field/surco`), con multiespectral (0.8.0)
y DSM (0.9.0); ver el README principal. Esta carpeta queda como el prototipo original y la
referencia de las mediciones; lo que cambió después está solo en `src/papa_field/surco`.

## Entorno

Va en un entorno aparte, para no tocar el de la app:

```
%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe -m venv .venv-motor
.venv-motor\Scripts\python.exe -m pip install pycolmap==3.12.5 numpy rasterio opencv-python-headless pillow pyproj shapely
```

`pycolmap` queda en 3.12.5 porque el Control inteligente de aplicaciones de Windows bloquea la DLL
de las versiones más nuevas, que todavía no tienen reputación (la de 3.12.6 desde el 5/10/2026).
La app también la fija en 3.12.5
(`requirements.txt`, `instalador/versiones.txt`): no hay firma de código propia, porque el
certificado de Microsoft no se emite para Argentina.

## Correr

```
.venv-motor\Scripts\python.exe experimentos\motor\coser.py <carpeta_fotos> <salida.tif>
```

La carpeta tiene las fotos RGB `*_D.JPG` y el `.MRK` de DJI. Referencia para comparar (2 RUTA,
219 fotos RGB): OpenDroneMap con el preset "rápido" tardó 4 min 42 s y dio 6,8 cm de resolución.

## Cómo funciona

1. Puntos SIFT con las fotos a 1.200 px (COLMAP).
2. El GPS del `.MRK` entra como restricción, en metros y con su precisión.
3. Lente: la calibración guardada para ese modelo de cámara o, en el primer vuelo, la de fábrica
   (`DewarpData` del XMP de DJI). Se guarda en `%LOCALAPPDATA%\PapaMotor\calibraciones.json`
   (en la app, `surco/calibraciones.json` en la carpeta de datos).
4. Pares de fotos vecinas por GPS con FLANN de OpenCV; COLMAP los verifica.
5. Aerotriangulación en un solo paso: cada cámara arranca en su GPS y con el rumbo **medido con las
   fotos** (el desplazamiento de los puntos entre fotos vecinas contra el avance del GPS). El rumbo
   del gimbal del XMP viene invertido 180° en algunas pasadas, así que solo se usa para afinar.
   Después, una triangulación y un ajuste global corto con el GPS. `--incremental` usa el método
   incremental de COLMAP (4 veces más lento y se arquea en vuelos largos).
6. Suelo suave, cada lugar con la foto más vertical que lo ve (hasta ~35°), viñeteo de la lente
   corregido, brillo igualado entre fotos y costuras fundidas en 3 m, en varios hilos.

## Resultados en 2 RUTA

| | Tiempo | Contra OpenDroneMap |
|---|---|---|
| Primer prototipo (incremental, 8.000 puntos, 20 vecinas) | 58 min | 4 a 9 m, con curvatura |
| Primer vuelo de un dron (calibración de fábrica, 1.600 px) | 4,0 min | 0,6 m de mediana |
| Vuelo siguiente (calibración guardada, 1.200 px) | **3,2 min** | **0,2 m de mediana** (0,6 m máx.) |

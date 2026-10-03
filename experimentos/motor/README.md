# Motor de cosido propio (experimento)

Prototipo para reemplazar a OpenDroneMap en WSL por un motor que corra nativo en Windows y Mac,
dentro de Papa Field, sin instalar nada aparte. Mismo enfoque que el modo rápido de PIX4Dfields:
aerotriangulación con COLMAP (`pycolmap`) y suelo suave en vez de nube densa.

Todavía no está conectado a la app.

## Entorno

Va en un entorno aparte, para no tocar el de la app:

```
%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe -m venv .venv-motor
.venv-motor\Scripts\python.exe -m pip install pycolmap==3.12.6 numpy rasterio opencv-python-headless pillow pyproj shapely
```

`pycolmap` queda en 3.12.6 porque el Control inteligente de aplicaciones de Windows bloquea la DLL
de las versiones más nuevas, que todavía no tienen reputación. Con la firma de código de Papa
Field, la DLL que viaje dentro de la app se firma junto con el resto.

## Correr

```
.venv-motor\Scripts\python.exe experimentos\motor\coser.py <carpeta_fotos> <salida.tif>
```

La carpeta tiene las fotos RGB `*_D.JPG` y el `.MRK` de DJI. Referencia para comparar (2 RUTA,
219 fotos RGB): OpenDroneMap con el preset "rápido" tardó 4 min 42 s y dio 6,8 cm de resolución.

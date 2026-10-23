# Papa Field

Versión de escritorio de **Papa Analytics**. Mismo análisis de lotes de papa con ortomosaicos de dron: índices VARI, TGI, NDVI y NDRE, lote, zonas, lecturas, cultivo, muestreo, dosis e informe PDF. Corre en una sola computadora con Windows o Mac, sin servidor ni login.

El backend **es el de la web**: el repo `papa-analytics` está como submódulo en `web/`, y la desktop llama a su API en el mismo proceso. Ver [PARIDAD.md](PARIDAD.md).

## Estructura

```
web/                 submódulo papa-analytics (backend/app se usa tal cual)
src/papa_field/
  backend.py         configura y arranca el backend de la web (DATA_DIR, DATABASE_URL, Alembic)
  api.py             los endpoints de la web llamados en el proceso
  tiler.py           TiTiler local para las vistas previas del informe
  app.py, espacio.py la ventana (Proyectos, Depósito, espacio de trabajo)
  visor.py, render.py mapa en Web Mercator
  cosido.py          el trabajo de cosido (tabla odm_jobs de la web): RGB y multiespectral con Surco
  surco/             Surco, el motor de cosido propio (pycolmap + OpenCV), en un proceso aparte
  portal.py          actualizaciones y aviso de errores con el portal (papa-portal)
scripts/             actualizar la web, migrar el formato viejo, traer proyectos del servidor
tests/
instalador/          construir.ps1 (Windows), construir-mac.sh (Mac), icono
iniciar.pyw          abre la app con el Python del entorno
```

Los datos quedan en `%LOCALAPPDATA%\Papa Field` (en Mac, `~/Library/Application Support/Papa Field`), con la forma de `data/` del servidor: `papa.db`, `projects/<id>/` (COG), `incoming/<vuelo>/` (Depósito), `reports/`.

## Entorno

Python 3.11, como el backend:

```
git submodule update --init
pymanager install 3.11
%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r web\backend\requirements.txt -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python.exe -m pip install --no-deps -r requirements-titiler.txt
```

## Usar

```
.venv\Scripts\pythonw.exe iniciar.pyw
```

**Exportar el ortomosaico:** en el panel de capas, **Exportar ortomosaico** guarda el GeoTIFF de la capa elegida (ortomosaico, multiespectral, DSM o un índice) con su georreferencia, para abrirlo en QGIS u otro programa (`api.exportar_capa`: copia el archivo del proyecto). Un campo grande pasa los 4 GB. Sigue andando con la prueba vencida.

**Pasar un proyecto a otra computadora:** en **Exportar ortomosaico → Proyecto completo** se guarda un `.papafield` (un ZIP con las capas y las zonas, sin las fotos) y en **Proyectos → Importar proyecto** otra Papa Field lo abre como proyecto nuevo, sin pisar ninguno (`papa_field/proyectos_io.py`). Exportar sigue andando con la prueba vencida; importar no.

**Procesar un vuelo con red de seguridad:** antes de coser, el diálogo revisa el vuelo (`revision.py`): menos de 3 fotos, fotos sin GPS ni `.MRK` (no deja procesar), disparos multiespectrales sin las 4 bandas, varias baterías juntas, el lugar que va a ocupar el cosido (según el preset; si queda menos del 70 % de lo estimado no deja procesar, y durante el cosido Surco se corta solo con un mensaje claro si quedan menos de 1,5 GB libres) y el tiempo estimado con lo que tardaron los cosidos anteriores en esa computadora (`historial-cosidos.json`; sin historial, una referencia). Al terminar, **Info → Calidad del cosido** muestra cuántas fotos se ubicaron, la escala y las alertas, por sensor (`calidad_rgb.json` y `calidad_ms.json` en la carpeta del proyecto).

**Depósito rápido:** cambiar de carpeta solo cambia el resaltado y el panel de archivos (no rehace la pantalla), la lista es un único widget de texto con todos los archivos, y el resumen de cada carpeta sale de `os.scandir` en la web (`deposito.scan_files`). Con 11.000 fotos en 4 carpetas, entrar bajó de ~2 s a 0,2 s y elegir una carpeta de ~2 s a 0,05–0,1 s.

**Depósito y espacio:** muestra lo que ocupa y lo que queda libre, y marca las carpetas que ya se procesaron (y se pueden borrar sin perder nada del proyecto). Las fotos que ya están en el mismo disco del Depósito se **enlazan** en vez de copiarse (`api._enlazar`): no ocupan lugar de más ni tardan; si el disco es otro (la tarjeta del dron, un disco de red), se copian como siempre.

**Modelo de superficie:** `motor.quitar_picos` descarta las celdas con una altura imposible respecto de su entorno (más de 40 m por encima o 12 m por debajo de la mediana de bloques de 15 m) antes de rellenar. Un árbol de cortina o un silo es relieve y se queda.

## Traer proyectos de la web

```
.venv\Scripts\python.exe scripts\importar_de_web.py --servidor --listar
.venv\Scripts\python.exe scripts\importar_de_web.py "2 RUTA" --servidor
```

Usa la copia diaria más nueva de la base (`P:\backups`), copiada otra vez con la API de backup de SQLite, y los rásters de `P:\proyectos`. La base de producción nunca se abre en vivo.

## Tests

```
.venv\Scripts\python.exe -m pytest
```

`scripts\actualizar_web.py --aplicar` corre además los tests de la web en este entorno.

## Portal: descargas, actualizaciones y errores

El portal ([jugauna/papa-portal](https://github.com/jugauna/papa-portal), en server1: https://papafield.jugauna.com) reparte los paquetes de instalación, lleva la lista de instalaciones con su versión y junta los errores.

- En **Configuración → Actualizaciones** se ingresa una vez con el usuario del portal. Después, **Buscar actualización** baja el paquete nuevo, verifica su SHA-256, lo descomprime y el `pythonw.exe` de la versión nueva espera a que se cierre la app, reemplaza la carpeta (si algo falla, vuelve la anterior) y la abre (`papa_field.instalar`).
- Al abrir, si hay internet, la app avisa en la barra si hay una versión nueva y manda los errores anotados.
- Los errores inesperados (todo lo que queda en el registro con su traza, incluidos los cálculos de la web) se guardan en `errores-pendientes.jsonl` y se mandan cuando hay conexión, sin rutas del equipo ni datos de proyectos. Se puede apagar en Configuración.
- Cada cosido que termina deja además su informe en `cosidos-pendientes.jsonl` (`cosido._informar`): resumen de etapas, fotos ubicadas, alertas automáticas (pocas fotos ubicadas, muchas devueltas al GPS, escala rara) y, si falló, el final de `surco.log` sin la carpeta de las fotos. Un mosaico roto no lanza ninguna excepción: así se ve en el portal (Administración → Cosidos).
- Errores e informes se mandan al abrir la app, al **Buscar actualización**, cada 30 minutos con la app abierta y apenas termina un cosido (`portal.enviar_todo`). Antes solo al abrir.
- `PAPA_FIELD_PORTAL` cambia la dirección del portal (para probar contra uno local).

## Licencia

Papa Field tiene **30 días de prueba desde la instalación**; después queda en **solo lectura**: se abren los proyectos y se exporta (zonas, VRA, muestreo, informe PDF, ortomosaico), pero no se crea, edita, calcula ni cose, ni en la app ni con Surco para la web (`papa_field/licencia.py`, que se aplica en `api._editor()`, `cosido.empezar` y `/task/new/init` de `nodo.py`). La barra muestra los días que quedan y Configuración el detalle.

- La licencia es del usuario del portal (**Administración → Usuarios**, con o sin vencimiento). El portal la firma con Ed25519 y la manda al ingresar y en cada búsqueda de actualización; la app la verifica con la clave pública, sin internet, en Python puro (`ed25519.py`: `cryptography` trae una DLL y el Control inteligente de aplicaciones bloquea las que no tienen reputación). Si el portal deja de mandarla, la instalación vuelve a la prueba.
- El inicio de la prueba queda en `licencia.json` (la carpeta de datos no se borra al desinstalar) y en el registro (`HKCU\Software\Papa Field`); vale la fecha más vieja, y la fecha que se usa nunca retrocede, así que atrasar el reloj no alarga la prueba.
- Es un freno para el uso normal, no una protección fuerte: el código va a la vista en la instalación. La autoprueba no la controla (trabaja en una carpeta temporal).

## Instalar

```
powershell -ExecutionPolicy Bypass -File instalador\construir.ps1
```

Arma `PapaField-<versión>-windows.zip` en `%LOCALAPPDATA%\Papa Field\paquete` (la carpeta `Papa Field` e `Instalar Papa Field.cmd`) y lo instala. **No hay ningún `.exe` propio**: el Control inteligente de aplicaciones de Windows bloquea cada `.exe` nuevo sin firma (le pasó a `Papa Field.exe` de PyInstaller y después al `setup.exe` de Inno Setup) y el certificado de Microsoft (Artifact Signing) no se emite para Argentina. La app es el Python oficial (`python\pythonw.exe`, firmado por la Python Software Foundation) con las librerías del `.venv` y el código como en el repo (`src\papa_field`, `web\backend`); `python311._pth` lo aísla de cualquier otro Python. `papa_field.instalar` instala para el usuario, sin administrador, en `%LOCALAPPDATA%\Programs\Papa Field`: copia la carpeta, crea los accesos directos (`pythonw.exe -m papa_field`) y la entrada de **Configuración → Aplicaciones → Aplicaciones instaladas**, cuyo desinstalar también es `pythonw.exe -m papa_field.instalar --desinstalar` (los proyectos no se borran). Con `-SoloConstruir` solo arma el paquete; con `-Publicar` lo copia a `P:\portal\versiones`. Al terminar, `construir.ps1` corre la autoprueba de la app instalada (`python\python.exe -m papa_field --autoprueba`, deja `autoprueba.txt` en la carpeta de datos) y falla si algo no anda.

### Mac

`instalador/construir-mac.sh [--autoprueba]` arma `Papa Field.app` y `PapaField-<versión>-macos.zip` en `paquete-mac/`. Tiene que correr en una Mac: sin una a mano, GitHub Actions lo hace (**Actions → Mac → Run workflow**, `.github/workflows/mac.yml`) en una Mac con Apple Silicon, con las pruebas y la autoprueba de la app armada, y deja el .zip como artefacto. El submódulo privado de la web se baja con una llave de solo lectura (secreto `WEB_DEPLOY_KEY`). El .zip se publica en el portal como plataforma Mac; "Buscar actualización" cambia `Papa Field.app` por la nueva y la abre. Sin firma de Apple, la primera vez hay que abrirla desde **Ajustes del Sistema → Privacidad y seguridad → Abrir igualmente**.

## Publicar una versión

`.\scripts\publicar.ps1 -Notas "qué cambió"` hace todo junto: revisa que lo commiteado esté pusheado, arma Windows (instala y corre la autoprueba), lanza Mac en GitHub, copia los dos `.zip` a la carpeta de versiones del portal y los registra en server1. Si falla a la mitad se vuelve a correr y saltea lo ya publicado. `-SinMac` publica solo Windows y `-Simular` muestra los pasos sin hacer nada. Necesita `gh` con la cuenta dueña del repo y `ssh` a server1 sin clave.

## Cosido con Surco

### En la app

Las fotos RGB se cosen con **Surco**, el motor propio (`src/papa_field/surco`): corre en esta computadora, viaja dentro del paquete de la app y no necesita WSL ni OpenDroneMap (ese camino se borró del código en la 0.9.0). Cada cámara arranca en su GPS (`.MRK` de DJI o EXIF) y con el rumbo medido con las fotos; un solo ajuste global con el GPS como restricción, el suelo como superficie suave y cada lugar con la foto más vertical. Corre en un proceso aparte (`python -m papa_field --surco`; en Mac, `--surco` en la app) que deja su avance en `projects/<id>/surco/estado.json`; se puede cancelar. La calibración de la lente de cada dron queda en `surco/calibraciones.json` dentro de la carpeta de datos. Además del ortomosaico deja un modelo de superficie (DSM) a 1 m con los puntos del modelo, como el de OpenDroneMap en fast-orthophoto. Mediciones y prototipo: `experimentos/motor`.

El multiespectral (DJI Mavic 3M: G, R, RE, NIR) también va con Surco (`surco/multiespectral.py`): agrupa las 4 bandas de cada disparo, corrige el viñeteo con un plano medido sobre el mismo vuelo, pasa a reflectancia con el sensor de sol (`Irradiance` del XMP), alinea las bandas entre sí (ECC sobre bordes, a la NIR) y ubica las cámaras con la NIR. Sale un GeoTIFF float32 de 4 bandas como el de la web. En 2 RUTA: 6 min, NDVI con r 0,89 contra OpenDroneMap.

### Para la web (Papa Analytics)

`python -m papa_field.nodo` (en la app: **Configuración → Cosido para la web**) es Surco con la API de NodeODM en el puerto 3001: la web (`NODEODM_URL` en server1) le manda las fotos por la red local y baja el `all.zip` como de NodeODM. Cose de a una tarea, las guarda en `<datos>/nodo` y borra las de más de 3 días. La opción deja un acceso directo en la carpeta Inicio de Windows para que arranque solo. Reemplaza al NodeODM en Docker: los dos no pueden usar el mismo puerto.

## Pendiente

- **Firma de Apple** para la Mac: sin ella, la primera vez se abre desde Privacidad y seguridad. La app de Mac es solo para Apple Silicon y `test_ventana` no corre en la Mac de GitHub: la ventana en Mac se prueba a mano.
- **Surco con más vuelos**: las mediciones (RGB 3,2 min y 0,2 m contra OpenDroneMap; multiespectral NDVI r 0,89) son de 2 RUTA. Falta probarlo con otros lotes, alturas y drones. El multiespectral está hecho para la Mavic 3M.
- **Cosido de la web**: depende de una computadora con Papa Field prendida en la red de server1 (Configuración → Cosido para la web). Si está apagada, la web no cose.

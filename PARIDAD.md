# Paridad con Papa Analytics (web)

La web (`papa-analytics`) es la referencia. Papa Field es su versión de escritorio: el mismo backend, en una sola computadora y sin servidor.

**Web en uso:** submódulo `web/` en `fed8707`, versión **1.0.3** (2026-10-19: el resumen de cada carpeta del Depósito en un solo recorrido, 25 veces más rápido; 2026-10-17: COG con BigTIFF para ortomosaicos de más de 4 GB; 2026-10-04: muestreo con tope de memoria, ecualización con 256 colores, sin mosaico de prueba, nombre del lote en el proyecto, Surco como motor de la web, "Procesar vuelo" que sabe si atiende Surco el ícono de Papa Field como favicon y la versión a la vista). Configuración muestra `Papa Field <versión> · web <versión> (<commit>)`.

## Cómo está armada

| Pieza | De dónde sale |
|---|---|
| Cálculo, reglas y API | `web/backend/app` **tal cual** (submódulo de git). La desktop no copia ni porta lógica: llama a las funciones de los endpoints en el mismo proceso (`src/papa_field/api.py`), sin HTTP. |
| Base de datos | `papa.db` en la carpeta local, con el esquema de las migraciones de Alembic de la web (`init_db()` al arrancar). Mismas tablas que el servidor. |
| Configuración | Por entorno, como el servidor: `DATA_DIR` y `DATABASE_URL` apuntan a `%LOCALAPPDATA%\Papa Field` (en Mac, `~/Library/Application Support/Papa Field`). Las rutas de los rásters salen de `settings.projects_dir`. |
| Cálculos largos | `services/background.py` y la tabla `tasks`. La ventana consulta la tarea como el frontend. |
| Errores para la persona | `HTTPException` y `app.core.errors.UserError`, mostrados tal cual. |
| Vistas previas del informe | TiTiler 0.18.5 local (la versión del servidor) en `127.0.0.1`. Lee los COG del disco con `path_dependency`. |
| Ventana | Propia (Tkinter). Sigue `ProjectWorkspace.tsx`, `LayerPanel`, `inspector/*Tab.tsx` y `CultivoPanel`. Es lo único que se porta a mano. |
| Mapa | Propio (`render.py`, `visor.py`): Web Mercator, los parámetros de capa de `layers.extra_qs` y la base ESRI hasta zoom 18. |

## Matriz por caso de uso

| CU | Estado | Nota |
|---|---|---|
| CU-01 Ingreso, CU-02 Roles, CU-03 Accesos | No aplica | Monousuario. La desktop llama a la API como editor. |
| CU-04 Proyecto y mapa | Igual | Incluye la fecha del vuelo cargada a mano en Info (hora argentina) y "Lote y zonas" en Capas: lote, zonas, exclusiones, "Sigue verde", anotaciones y puntos de muestreo, cada uno con su cantidad. Las elecciones y el mapa satelital quedan guardados en la configuración de la desktop (en la web, en el navegador). |
| CU-05 Lote | Igual | Polígono, rectángulo y círculo geodésico; borde automático; KML/GeoJSON. |
| CU-06 Índices y lecturas | Igual | Salvo la ecualización (ver abajo). |
| CU-07 Informe | Igual | Mismo `informe.py`, con TiTiler local. Página de Cultivo y puntos de muestreo. |
| CU-08 Depósito | Igual | Mismo endpoint de subida y la misma pantalla: card "Nueva carpeta" y "Carpetas" a la izquierda, archivos de la elegida a la derecha. Se elige una carpeta de la computadora y se sube archivo por archivo. |
| CU-09 Cosido | Igual en resultado | RGB con **Surco**, el motor propio (en 2 RUTA: 3,2 min contra 4,7 de OpenDroneMap y 0,2 m de diferencia). Multiespectral también con Surco (2 RUTA: 6 min, NDVI r 0,89 contra ODM, reflectancia calibrada con el sensor de sol), sin WSL. Trabajo en `odm_jobs`, ingesta como `odm_worker`. |
| CU-10 Cultivo | Igual | Margen, exclusiones, canopia, curva del lote, diferencia, desecación, dosis con precio y Shapefile. |
| CU-11 Muestreo | Igual, con protección | El endpoint de la web corre en otro proceso con un tope de 3 minutos. |

## Diferencias a propósito

- **Sin login ni roles**: la desktop la usa una persona.
- **Muestreo en un proceso aparte con tope de tiempo**: mismos puntos, pero si no termina se corta (ver abajo).
- **Ecualización del histograma**: la desktop colorea en forma continua según la distribución; la web probablemente deja casi todo transparente (ver abajo).
- **Extras**: actualizaciones y aviso de errores con el portal (`papa-portal`), "Ver avance del cosido", Configuración (organización y contacto del informe, mapa satelital) y `--autoprueba`.

## Falta en la desktop

Nada de la web, al commit de arriba. Lo último que faltaba (cancelar el cosido con su avance, y
elegir una zona tocándola en el mapa y mover o sumar sus vértices, como `MapCanvas.tsx`) ya está.

## Problemas de la web

Abiertos: ninguno.

Corregidos en la web el 2026-10-04 (`5520017`, `057cd52`, `3bc70af`, `79a8603`, `eac5f0b`):
1. **El muestreo llenaba la memoria con zonas salpicadas**: la grilla de candidatos de `spread_points` se calculaba con el área de la zona sobre su caja; pocos parches chicos en puntas de un lote grande pedían miles de millones de puntos. Ahora tiene tope (200 mil).
2. **La ecualización dejaba casi todo transparente**: el colormap tenía 17 de los 256 valores (TiTiler lo usa como tabla exacta). Ahora van los 256, sobre el rango elegido.
3. **`field_name` del proyecto** ahora sale con el lote guardado.
4. **"Crear mosaico de prueba" pisaba el ortomosaico y el DSM reales sin confirmar** (así se perdió LOTE OTAMENDI en el servidor el 30/09): se quitó el botón y el endpoint, en la web y en la desktop.
5. **Cosido de la web con Surco**: la web detecta el motor en `/info` (`odm_engine()`) y con Surco no achica las fotos.
6. **"Procesar vuelo" no sabía de Surco**: con la Yoga apagada pedía `docker compose --profile odm up -d` y las calidades describían a NodeODM. Ahora `/api/odm/status` dice el motor, el aviso manda a Configuración → Cosido para la web y con Surco ofrece Rápido (con DSM) y Calidad. CU-09 y TC-09 al día, con test.

Corregidos antes: el interruptor del satelital que no se aplicaba mientras bajaban teselas (`aa71995`, `4f0d3a2`; el mapa de la desktop no lo tenía), las zonas que no aparecían si cargaban antes que el mapa (`230b36b`) y la fecha y el clima tomados de otro vuelo (`42b987f`).

## Actualizar

```
.venv\Scripts\python.exe scripts\actualizar_web.py            # qué cambió
.venv\Scripts\python.exe scripts\actualizar_web.py --aplicar  # traerlo, instalar y probar
```

Con `--aplicar` el script mueve el submódulo y corre los tests de la web y los de la desktop. Las migraciones nuevas las aplica `init_db()` la próxima vez que se abre la app. Hay que portar a mano solo lo que el script lista en "Interfaz a portar". Después se actualiza el commit al principio de este archivo y se commitea el submódulo.

"""Papa Field: la versión de escritorio de Papa Analytics.

El backend de la web (submódulo web/, paquete `app`) es una dependencia: papa_field.backend
lo deja en el path y configurado antes de que nada lo importe.
"""

__version__ = "0.13.2"

from papa_field import backend as _backend  # noqa: E402

_backend.preparar()

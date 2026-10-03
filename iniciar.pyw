"""Abre Papa Field desde el código, con el Python del entorno (.venv).

Sirve en las PC donde el Control inteligente de aplicaciones de Windows bloquea el .exe
sin firma digital: pythonw.exe sí está firmado.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

if __name__ == "__main__":
    from papa_field.app import main

    main()

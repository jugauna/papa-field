"""python -m papa_field.surco <trabajo>: el proceso aparte del cosido (en el .exe: --surco <trabajo>)."""

import sys
from pathlib import Path

from papa_field.surco import ejecutar

if __name__ == "__main__":
    sys.exit(ejecutar(Path(sys.argv[1])))

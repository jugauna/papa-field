import multiprocessing
import sys

if __name__ == "__main__":
    # El muestreo corre en otro proceso; en el .exe hace falta para que ese proceso arranque.
    multiprocessing.freeze_support()
    if "--surco" in sys.argv:
        # El cosido con Surco corre en otro proceso del mismo .exe.
        from pathlib import Path

        from papa_field.surco import ejecutar

        sys.exit(ejecutar(Path(sys.argv[sys.argv.index("--surco") + 1])))
    if "--autoprueba" in sys.argv:
        from papa_field.autoprueba import main as autoprueba

        sys.exit(autoprueba())
    from papa_field.app import main

    main()

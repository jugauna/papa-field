import multiprocessing
import sys

if __name__ == "__main__":
    # El muestreo corre en otro proceso; en el .exe hace falta para que ese proceso arranque.
    multiprocessing.freeze_support()
    if "--autoprueba" in sys.argv:
        from papa_field.autoprueba import main as autoprueba

        sys.exit(autoprueba())
    from papa_field.app import main

    main()

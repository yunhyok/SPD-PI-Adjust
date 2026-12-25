from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from pi_adjust.app import main

    raise SystemExit(main())

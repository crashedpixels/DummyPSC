"""AppImage entry point: dispatch to the GUI, daemon, or CLI."""

import sys


def main() -> int:
    command, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("gui", [])
    if command == "daemon":
        from dummycontroller.daemon import main as run
    elif command == "cli":
        from dummycontroller.cli import main as run
    elif command == "gui":
        from dummycontroller.gui import main as run
    elif command in ("-V", "--version"):
        from dummycontroller import __version__

        print(f"dummycontroller {__version__}")
        return 0
    else:
        known = command in ("-h", "--help")
        print(
            "usage: DummyController.AppImage [gui|daemon|cli|setup|--version] [options]\n\n"
            "  gui      desktop app; runs the relay while it is open (default)\n"
            "  daemon   controller relay; try 'daemon --simulate' without a controller\n"
            "  cli      command-line client, e.g. 'cli status'\n"
            "  setup    install device permissions, controller hiding, and the app menu entry (uses sudo)",
            file=sys.stdout if known else sys.stderr,
        )
        return 0 if known else 2
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open the LogLens desktop investigation workspace.")
    parser.add_argument("--sample", action="store_true", help="Open the bundled synthetic checkout incident.")
    parser.add_argument("--text-scale", type=float, default=1.0, help="Scale application text from 1 through 2.")
    options = parser.parse_args(argv)
    if not 1.0 <= options.text_scale <= 2.0:
        parser.error("--text-scale must be from 1 through 2")

    try:
        from PySide6.QtWidgets import QApplication
    except ModuleNotFoundError as error:
        if error.name != "PySide6":
            raise
        print("The desktop extra is required. Run uv sync --locked --extra desktop.", file=sys.stderr)
        return 2
    from .theme import Theme
    from .window import Window

    app = QApplication(["LogLens"])
    app.setApplicationName("LogLens")
    theme = Theme(app, options.text_scale)
    window = Window(theme)
    if options.sample:
        window.load_sample()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

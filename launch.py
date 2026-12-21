"""Entry point for the packaged one-file build: start the local UI and open it.

A double-clicked executable gets no command line, so the browser has to be
opened for the user. Everything else is app.main's own argument handling.
"""
from optionscan.app import main

if __name__ == "__main__":
    main(["--open"])

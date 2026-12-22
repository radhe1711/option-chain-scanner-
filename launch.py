"""Entry point of the packaged Windows app."""
import os
import sys

from optionscan.app import main

if __name__ == "__main__":
    # With no console there is nowhere to print, and Windows hands over None.
    sys.stdout = sys.stderr = sys.stdout or open(os.devnull, "w")
    main(["--window"])

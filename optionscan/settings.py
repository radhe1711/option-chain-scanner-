"""Where the config and the credentials come from when the app is not run from
its own folder.

A desktop shortcut starts the process in whatever directory Windows feels like,
so a bare relative "config.yaml" resolves against the wrong place and the app
dies on startup. Both lookups below therefore walk a fixed list of locations
instead of trusting the working directory.
"""
import os
import pathlib

PKG_DIR = pathlib.Path(__file__).resolve().parent
APP_DIR = PKG_DIR.parent                       # the checkout, next to config.yaml
USER_DIR = pathlib.Path.home() / ".optionscan"


def config_path(explicit=None):
    """First config.yaml that exists: the one asked for, cwd, ~/.optionscan, the checkout."""
    if explicit:
        p = pathlib.Path(explicit).expanduser()
        if not p.is_file():
            raise RuntimeError(f"config file not found: {p}")
        return p
    for p in (pathlib.Path.cwd() / "config.yaml", USER_DIR / "config.yaml",
              APP_DIR / "config.yaml"):
        if p.is_file():
            return p
    raise RuntimeError(
        "no config.yaml found. Looked in the current directory, "
        f"{USER_DIR} and {APP_DIR}. Pass --config with its path.")


def load_env(path=None):
    """Read KEY=VALUE lines from a .env file into the environment.

    Credentials are read from the environment, which is fine on a server and
    awkward on a desktop, where a shortcut carries no exports. A .env file next
    to the config is the hands-off equivalent. Real environment variables always
    win, so a shell export still overrides the file.

    Returns the file used, or None. The file holds a PIN and a TOTP secret, so
    it is created 0600 by `optionscan-setup` and must never enter a git repo.
    """
    candidates = [pathlib.Path(path)] if path else [
        pathlib.Path.cwd() / ".env", USER_DIR / ".env", APP_DIR / ".env"]
    for p in candidates:
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
        return p
    return None

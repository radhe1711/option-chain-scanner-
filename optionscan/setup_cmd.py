"""First-run setup: write credentials and a private config to ~/.optionscan.

Run once with `optionscan-setup`. It asks for the three Dhan values, writes
them to ~/.optionscan/.env at mode 0600, and copies config.yaml there so the
app has somewhere to read from no matter which directory it is started in.

Nothing is sent anywhere by this command. Use --check to test the credentials
against Dhan afterwards.
"""
import argparse
import getpass
import os
import shutil
import stat
import sys

from . import settings

FIELDS = [
    ("DHAN_CLIENT_ID", "Dhan client id (numeric)", False),
    ("DHAN_PIN", "Dhan PIN", True),
    ("DHAN_TOTP_SECRET", "TOTP base32 secret from the DhanHQ API page", True),
]


def write_env(values, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# optionscan credentials. Full account access: keep this file private.",
             "# Mode 0600, never in a git repo. Delete it to revoke local access.",
             ""]
    lines += [f"{k}={v}" for k, v in values.items() if v]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass          # Windows ignores POSIX modes; NTFS inheritance applies instead
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Set up optionscan credentials and config.")
    ap.add_argument("--check", action="store_true",
                    help="only test the stored credentials against Dhan, write nothing")
    a = ap.parse_args(argv)

    env_path = settings.USER_DIR / ".env"
    if a.check:
        settings.load_env()
        from . import dhan
        try:
            token, cid = dhan.credentials()
        except RuntimeError as e:
            return f"credentials not usable: {e}"
        print(f"token acquired for client {cid}, length {len(token)}")
        try:
            print("expiries:", dhan.expiry_list(13, "IDX_I")[:3])
        except RuntimeError as e:
            return f"token works but the chain call failed: {e}"
        return 0

    print(f"Writing to {settings.USER_DIR}. Leave a field blank to skip it.\n")
    print("These three values together are full access to your trading account.")
    print("Anyone who can read this machine can trade it. See README section 5.\n")
    values = {}
    for key, prompt, secret in FIELDS:
        current = os.environ.get(key)
        hint = " [already set in the environment]" if current else ""
        values[key] = (getpass.getpass(f"{prompt}{hint}: ") if secret
                       else input(f"{prompt}{hint}: ")).strip()
    if not any(values.values()):
        return "nothing entered; no file written"
    write_env(values, env_path)
    print(f"\ncredentials -> {env_path}")

    user_cfg = settings.USER_DIR / "config.yaml"
    if not user_cfg.is_file():
        shutil.copy(settings.APP_DIR / "config.yaml", user_cfg)
        print(f"config      -> {user_cfg}")
    print("\nTest it with:  optionscan-setup --check")
    print("Then run:      optionscan-ui")
    return 0


if __name__ == "__main__":
    sys.exit(main())

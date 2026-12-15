"""Sign the pipeline in to VOSU once (OAuth device-code flow). Run on the server, or wherever DATABASE_URL points.

    python -m scripts.vosu_login --new-key      # print a new VOSU_TOKEN_KEY to store with scripts/set_secret.sh (first time only)
    python -m scripts.vosu_login                # print a link and a code; approve them in a browser signed in to VOSU

The token set is stored encrypted in vendor_tokens (see app/vendors/vosu_auth.py). Nothing secret is printed except by --new-key.
Run it again whenever the workers report "run scripts/vosu_login.py again".
"""
from __future__ import annotations

import argparse
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--new-key", action="store_true", help="print a new Fernet key for VOSU_TOKEN_KEY and exit")
    args = parser.parse_args(argv)

    from app.vendors import vosu_auth

    if args.new_key:
        print(vosu_auth.new_key())
        return 0
    vosu_auth._fernet()   # fail early, before asking a person to sign in, when the key is missing
    client_id = vosu_auth.client_id()
    device = vosu_auth.start_device_flow(client_id)
    link = device.get("verification_uri_complete") or device.get("verification_uri")
    print(f"Open {link} in a browser signed in to VOSU", flush=True)
    print(f"and confirm the code {device.get('user_code')} (valid {int(device.get('expires_in') or 600) // 60} minutes).", flush=True)
    tokens = vosu_auth.wait_for_device_token(client_id, device)
    vosu_auth.save(client_id, tokens)
    print("Signed in: the VOSU token is stored (encrypted) in vendor_tokens.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

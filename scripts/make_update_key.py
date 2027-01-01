#!/usr/bin/env python3
"""Create the secret key used to sign DeckOps updates — run this ONCE.

What this does, in plain terms:
  DeckOps can check that an update really came from you (and was not altered
  on the way) before installing it. That check needs a matched pair:
    * a SECRET key, which only you hold, used to stamp ("sign") each update;
    * a PUBLIC key, which DeckOps ships with, used to check the stamp.
  Anyone may see the public key; the secret key must never be committed to
  git, uploaded, or shared. This script keeps the secret key OUTSIDE the
  DeckOps folder (~/.config/deckops/) so it cannot be committed by accident.

After running it:
  1. Copy the PUBLIC key it prints and give it to whoever maintains DeckOps
     (for example paste it into the chat/PR). It gets embedded in
     src/update_manifest.py as UPDATE_PUBLIC_KEY_PEM.
  2. Back up ~/.config/deckops/update_signing_key.pem somewhere safe
     (a USB stick is fine). Without it, signed updates stop working.
  3. Before pushing an update, run scripts/sign_update.py.

Needs:  pip install cryptography
"""
import os
import sys

KEY_PATH = os.path.expanduser("~/.config/deckops/update_signing_key.pem")


def main(argv):
    if "--force" not in argv and os.path.exists(KEY_PATH):
        print(f"A key already exists at {KEY_PATH}.")
        print("Run with --force only if you really mean to replace it --")
        print("existing installs will reject updates signed with the old key.")
        return 1
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.backends import default_backend
    except ImportError:
        print("The 'cryptography' package is missing. Install it with:")
        print("  pip install cryptography")
        return 1

    key = rsa.generate_private_key(65537, 3072, default_backend())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
    fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    try:
        os.chmod(KEY_PATH, 0o600)
    except OSError:
        pass

    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    print(f"Secret key written to {KEY_PATH} (readable only by you).")
    print("Never commit, upload, or share that file. Back it up somewhere safe.\n")
    print("Give this PUBLIC key to whoever maintains DeckOps (it is safe to share):\n")
    print(public_pem)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

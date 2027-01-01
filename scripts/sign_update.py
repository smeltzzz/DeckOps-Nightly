#!/usr/bin/env python3
"""Sign the current DeckOps main tree and write update.sig in the repo root.

Run this after pushing changes to main, then commit update.sig:

    python3 scripts/sign_update.py
    git add update.sig && git commit -m "Sign update" && git push

Why it converges: update.sig itself is excluded from the signed bytes, so
the signature stays valid for the commit that adds it. Sign again whenever
the pushed files change (not needed for a commit that only touches
update.sig, VERSION, or other files DeckOps never installs).

The secret key lives at ~/.config/deckops/update_signing_key.pem — see
scripts/make_update_key.py. It must never be inside this repo.

Needs:  pip install cryptography
"""
import base64
import json
import os
import sys
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

KEY_PATH = os.path.expanduser("~/.config/deckops/update_signing_key.pem")


def _api(url):
    req = urllib.request.Request(url, headers={"User-Agent": "DeckOps"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def main():
    if os.path.commonpath([os.path.abspath(KEY_PATH), REPO_ROOT]) == REPO_ROOT:
        print(f"Refusing: the secret key ({KEY_PATH}) is inside the repo.")
        print("Move it outside the DeckOps folder first (see make_update_key.py).")
        return 1
    if not os.path.isfile(KEY_PATH):
        print(f"No secret key at {KEY_PATH}.")
        print("Create one first:  python3 scripts/make_update_key.py")
        return 1
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.backends import default_backend
    except ImportError:
        print("The 'cryptography' package is missing. Install it with:")
        print("  pip install cryptography")
        return 1

    import update_manifest as updates
    from identity import GITHUB_REPO, GITHUB_USER

    api = f"https://api.github.com/repos/{GITHUB_USER}/{GITHUB_REPO}"
    sha = _api(f"{api}/commits/main")["sha"]
    tree_data = _api(f"{api}/git/trees/{sha}?recursive=1")
    tree = updates.parse_tree(tree_data)
    payload = updates.canonical_tree_bytes(tree)

    with open(KEY_PATH, "rb") as f:
        key = serialization.load_pem_private_key(
            f.read(), password=None, backend=default_backend())
    signature = key.sign(payload, padding.PKCS1v15(), hashes.SHA256())

    # Self-check with the same plain-Python verifier the launcher uses.
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    if not updates._rsa_sha256_verify(public_pem, payload, signature):
        print("Internal check failed: signature does not verify. Nothing written.")
        return 1

    b64 = base64.b64encode(signature).decode()
    wrapped = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64)) + "\n"
    sig_path = os.path.join(REPO_ROOT, "update.sig")
    with open(sig_path, "w", encoding="utf-8") as f:
        f.write(wrapped)
    print(f"Signed tree of {sha[:12]}... -> {sig_path}")
    print("Now commit and push it:")
    print("  git add update.sig && git commit -m \"Sign update\" && git push")
    return 0


if __name__ == "__main__":
    sys.exit(main())

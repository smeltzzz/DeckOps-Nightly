# Security notes

DeckOps runs as the desktop user and edits Steam configuration and game files on
that user's behalf. It does not ask for elevated privileges.

## Update trust model

DeckOps authenticates its own updates through **GitHub over HTTPS**, plus an
optional maintainer signature:

- The launcher resolves `main` to a commit SHA and applies only that immutable commit.
- File paths, modes, sizes and Git blob SHA-1 hashes come from GitHub's tree API.
- The staged archive and every individual file are verified before the atomic apply.
- Rollback journals and backups restore the previous install on failure.

When a public key is embedded (`UPDATE_PUBLIC_KEY_PEM` in
`src/update_manifest.py`), the launcher and the in-app update check additionally
require a valid RSA-SHA256 signature (`update.sig`, produced by
`scripts/sign_update.py`) over the canonical tree bytes for the exact commit
being installed; an unsigned or mismatched tree is refused. The secret key
never enters the repository (`scripts/make_update_key.py` writes it to
`~/.config/deckops/` on the maintainer's machine). Until a key is embedded,
signature checking is off and the GitHub-over-HTTPS authentication above is the
whole story: someone who can publish to the repository or replace the
GitHub/HTTPS path can then produce an update that verifies. There is no
TUF-style signed metadata root, rollback/freshness policy, or key-rotation
process; a compromised signing key is rotated by embedding a new public key in
a normally-distributed update.

Third-party clients, game files, and tools downloaded by DeckOps have separate
trust boundaries. DeckOps verifies GitHub-published release digests where
available and refuses unverifiable releases in the main install paths. The
code files it installs from game-mod CDNs are additionally checked against
SHA-1/BLAKE3 fingerprints embedded in DeckOps itself (IW3SP-MOD binaries,
AlterWare SP clients, IW4x DLC), so a digest list served by the same CDN
cannot vouch for a replaced file; when upstream publishes a different build,
the install is refused until DeckOps is updated with the new fingerprints.
Upstream projects remain responsible for their own code and distribution.

## Dependencies

Python dependencies are pinned with sha256 hashes in `requirements.txt` and
`requirements-pyqt5.txt` (Qt runtime), `requirements-blake3.txt` (the BLAKE3
hasher for DLC downloads; installed separately and non-fatally, so a platform
with no wheel keeps its UI and the DLC path falls back to size checks), and
`requirements-dev.txt` (test, lint and
coverage tools, plus both Qt runtimes). pip verifies every downloaded wheel
against the digests PyPI publishes for the pinned release, all platforms
included. Update versions deliberately together -- replace a package's whole
hash block -- then run the test suite before shipping. CI installs from
`requirements-dev.txt`, so a lock that no longer resolves or verifies fails
there first.

## Reporting

Please report security issues privately to the maintainer (for example through
GitHub's private vulnerability reporting for the repository) rather than opening
a public issue with reproduction details.

# Security notes

DeckOps runs as the desktop user and edits Steam configuration and game files on
that user's behalf. It does not ask for elevated privileges.

## Update trust model

DeckOps currently authenticates its own updates through **GitHub over HTTPS**:

- The launcher resolves `main` to a commit SHA and applies only that immutable commit.
- File paths, modes, sizes and Git blob SHA-1 hashes come from GitHub's tree API.
- The staged archive and every individual file are verified before the atomic apply.
- Rollback journals and backups restore the previous install on failure.

This protects against partial downloads, stale mixed versions, path traversal,
and tampering without the ability to replace what GitHub serves. It is **not**
an independent publisher signature: someone who can publish to the repository
or replace the GitHub/HTTPS path can produce an update that verifies. There is
no TUF-style signed metadata root, rollback/freshness policy, or key-rotation
process yet. Treat that as a known trust boundary until release signing is added.

Third-party clients, game files, and tools downloaded by DeckOps have separate
trust boundaries. DeckOps verifies GitHub-published release digests where
available and refuses unverifiable releases in the main install paths; upstream
projects remain responsible for their own code and distribution.

## Dependencies

Python Qt dependencies are pinned in `requirements.txt` and
`requirements-pyqt5.txt`. Update those versions deliberately together, then
run the test suite before shipping.

## Reporting

Please report security issues privately to the maintainer (for example through
GitHub's private vulnerability reporting for the repository) rather than opening
a public issue with reproduction details.

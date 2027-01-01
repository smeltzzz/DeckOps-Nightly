"""Signed DeckOps updates (update_manifest.verify_update_signature) and the
"what's new" subjects list.

The RSA numbers below are a TEST-ONLY fixture keypair (generated for these
tests; the private half signs test payloads in-process). They must never be
used to sign a real release -- production signing uses the maintainer's own
key from scripts/make_update_key.py.
"""

import base64
import hashlib
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import update_manifest as updates  # noqa: E402
import ui_manage  # noqa: E402

_TEST_N = 24168428668609857193010056407839923522883929043324957632800637169660350866468454931455479700650752611387136204765477747426153979029007689145538538327194200158156443772849570995824748542184142580187541531909592668280871848703850987431525827755362791691908885950412321297088520938945554758720668715655076508538507738801342771772991279813999915393594508657125447848021534266957536406978685462993131302582230376519835561510035550790882262763967461711761823660850634755260599191564252503389531760634789018561668147548212136021322393113639947256018175610138112737807232091790588594771023799359217879285997587171765745669783
_TEST_E = 65537
_TEST_D = 1511978844641964302475566951068002600726675146522305358720762506608594207127586938965278648285214240912572416185337424118394667348504379594682515329378766508208209400318648108440750553472923456654545070430891403939020317983517540449963469395867791414572324525026939245282251794401281329794692185089122384073219708431718720567385082464652554254350747899425546032166425655580250518142379902543941109388049200741904511751792217959977172533834653152091236988980614194065081195145988599658234451777765274178667592722261903086376476786905093377808540798287046672183778062683418990215284466773473921105272092858031175907873


def _der_len(n):
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _der_int(x):
    b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return b"\x02" + _der_len(len(b)) + b


def _fixture_pem():
    alg = bytes.fromhex("06092a864886f70d0101010500")  # rsaEncryption + NULL
    alg_seq = b"\x30" + _der_len(len(alg)) + alg
    rsa_seq_body = _der_int(_TEST_N) + _der_int(_TEST_E)
    rsa_seq = b"\x30" + _der_len(len(rsa_seq_body)) + rsa_seq_body
    bitstring = b"\x03" + _der_len(len(rsa_seq) + 1) + b"\x00" + rsa_seq
    spki_body = alg_seq + bitstring
    der = b"\x30" + _der_len(len(spki_body)) + spki_body
    b64 = base64.b64encode(der).decode()
    lines = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
    return f"-----BEGIN PUBLIC KEY-----\n{lines}\n-----END PUBLIC KEY-----\n"


def _sign(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    t = bytes.fromhex("3031300d060960864801650304020105000420") + digest
    k = (_TEST_N.bit_length() + 7) // 8
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    s = pow(int.from_bytes(em, "big"), _TEST_D, _TEST_N)
    return base64.b64encode(s.to_bytes(k, "big")).decode()


TREE = {
    "src/main.py": ("a" * 40, "100644", 10),
    "src/ui_manage.py": ("b" * 40, "100644", 20),
    "launcher.sh": ("c" * 40, "100755", 30),
}


class CanonicalTreeTests(unittest.TestCase):
    def test_sorted_lines_skip_protected_and_signature(self):
        tree = dict(TREE)
        tree["VERSION"] = ("d" * 40, "100644", 41)
        tree["update.sig"] = ("e" * 40, "100644", 400)
        tree["logs/notes.txt"] = ("f" * 40, "100644", 1)
        tree["deckops.json"] = ("1" * 40, "100644", 2)
        got = updates.canonical_tree_bytes(tree).decode()
        self.assertEqual(
            got,
            "launcher.sh " + "c" * 40 + " 100755 30\n"
            "src/main.py " + "a" * 40 + " 100644 10\n"
            "src/ui_manage.py " + "b" * 40 + " 100644 20\n")

    def test_empty_tree(self):
        self.assertEqual(updates.canonical_tree_bytes({}), b"")


class VerifySignatureTests(unittest.TestCase):
    def setUp(self):
        self._patcher = patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", _fixture_pem())
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_fixture_pem_parses(self):
        n, e = updates._rsa_public_key(_fixture_pem())
        self.assertEqual((n, e), (_TEST_N, _TEST_E))

    def test_valid_signature(self):
        sig = _sign(updates.canonical_tree_bytes(TREE))
        self.assertTrue(updates.verify_update_signature(TREE, sig))

    def test_tampered_tree_rejected(self):
        sig = _sign(updates.canonical_tree_bytes(TREE))
        tampered = dict(TREE)
        tampered["src/main.py"] = ("9" * 40, "100644", 10)
        self.assertFalse(updates.verify_update_signature(tampered, sig))
        added = dict(TREE, **{"src/new.py": ("9" * 40, "100644", 1)})
        self.assertFalse(updates.verify_update_signature(added, sig))

    def test_garbage_missing_and_oversized_signatures(self):
        self.assertFalse(updates.verify_update_signature(TREE, ""))
        self.assertFalse(updates.verify_update_signature(TREE, None))
        self.assertFalse(updates.verify_update_signature(TREE, "!!!not-b64!!!"))
        self.assertFalse(updates.verify_update_signature(TREE, base64.b64encode(b"short").decode()))
        self.assertFalse(updates.verify_update_signature(
            TREE, base64.b64encode(b"\xff" * 256).decode()))

    def test_wrong_key_rejected(self):
        with patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", _fixture_pem().replace("M", "N", 1)):
            sig = _sign(updates.canonical_tree_bytes(TREE))
            # Corrupted PEM body either fails to parse or gives another key;
            # both must not verify.
            self.assertFalse(updates.verify_update_signature(TREE, sig))

    def test_disabled_key_passes_anything(self):
        with patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", None):
            self.assertTrue(updates.verify_update_signature(TREE, None))
            self.assertTrue(updates.verify_update_signature(TREE, "garbage"))


class UiManageGateTests(unittest.TestCase):
    def test_noop_when_key_not_embedded(self):
        with patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", None), \
                patch.object(ui_manage.urllib.request, "urlopen",
                             side_effect=AssertionError("must not fetch")):
            ui_manage._verify_signed_tree("a" * 40, TREE)  # no error

    def test_missing_signature_refused(self):
        err = urllib.error.HTTPError("url", 404, "Not Found", {}, None)
        with patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", _fixture_pem()), \
                patch.object(ui_manage.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(RuntimeError) as cm:
                ui_manage._verify_signed_tree("a" * 40, TREE)
        self.assertIn("no signature", str(cm.exception))

    def test_valid_signature_accepted_invalid_refused(self):
        class FakeResp:
            def __init__(self, body):
                self._body = body
            def read(self):
                return self._body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        good = _sign(updates.canonical_tree_bytes(TREE)).encode()
        with patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", _fixture_pem()), \
                patch.object(ui_manage.urllib.request, "urlopen", return_value=FakeResp(good)):
            ui_manage._verify_signed_tree("a" * 40, TREE)
        with patch.object(updates, "UPDATE_PUBLIC_KEY_PEM", _fixture_pem()), \
                patch.object(ui_manage.urllib.request, "urlopen",
                             return_value=FakeResp(b"AQID")):
            with self.assertRaises(RuntimeError) as cm:
                ui_manage._verify_signed_tree("a" * 40, TREE)
        self.assertIn("does not match", str(cm.exception))


class WhatsNewTests(unittest.TestCase):
    def test_subjects_cleaned_and_newest_first(self):
        data = {"commits": [
            {"commit": {"message": "feat: faster installs\n\nLong body."}},
            {"commit": {"message": "Merge pull request #12 from someone"}},
            {"commit": {"message": "fix(ui): stop buttons overlapping"}},
            {"commit": {"message": "Refactor the cache cleanup"}},
            {"commit": {"message": "feat: faster installs"}},
        ]}
        # Newest first; the duplicate keeps its newest position.
        self.assertEqual(updates.whats_new_subjects(data), [
            "faster installs",
            "Refactor the cache cleanup",
            "stop buttons overlapping",
        ])

    def test_cap_and_truncation(self):
        data = {"commits": [
            {"commit": {"message": f"fix: change number {i} " + "x" * 100}}
            for i in range(10)
        ]}
        out = updates.whats_new_subjects(data, limit=3)
        self.assertEqual(len(out), 3)
        self.assertTrue(all(len(s) <= 80 for s in out))
        self.assertTrue(out[0].endswith("\u2026"))

    def test_bad_shapes(self):
        self.assertEqual(updates.whats_new_subjects(None), [])
        self.assertEqual(updates.whats_new_subjects({}), [])
        self.assertEqual(updates.whats_new_subjects({"commits": "nope"}), [])
        self.assertEqual(updates.whats_new_subjects({"commits": [None, {}, {"commit": None}]}), [])

    def test_ui_status_includes_whats_new(self):
        fake_changes = ("0" * 40, "a" * 40, {"src/x.py": ("b" * 40, "100644", 1)}, [])
        with patch.object(ui_manage, "_remote_changes", return_value=fake_changes), \
                patch.object(ui_manage, "_whats_new", return_value=["Faster installs"]):
            status = ui_manage._check_update_status()
        self.assertTrue(status.startswith("UPDATE|"))
        self.assertIn("What's new:", status)
        self.assertIn("• Faster installs", status)


if __name__ == "__main__":
    unittest.main()

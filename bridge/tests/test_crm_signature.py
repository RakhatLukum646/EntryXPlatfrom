from pathlib import Path
import os, sys, subprocess, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crm_signature as sig


@unittest.skipUnless(sig.verifier(), "Local OpenSSL needed")
class SignatureTests(unittest.TestCase):
    def test_detached(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CRM_SIGNATURE_TRUST=folder),
        ):
            path = Path(folder)

            def run(*args):
                subprocess.run(
                    [sig.verifier(), *args], check=True, capture_output=True, cwd=path
                )

            for login in ("demo", "other"):
                run(
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=" + login,
                    "-keyout",
                    login + ".key",
                    "-out",
                    login + ".crt",
                    "-addext",
                    "extendedKeyUsage=emailProtection",
                )
            (path / "ca.pem").write_bytes((path / "demo.crt").read_bytes())
            (path / "doc").write_bytes(b"Local test")
            run(
                "cms",
                "-sign",
                "-binary",
                "-in",
                "doc",
                "-signer",
                "demo.crt",
                "-inkey",
                "demo.key",
                "-outform",
                "DER",
                "-out",
                "test.p7s",
            )
            data = (path / "test.p7s").read_bytes()
            self.assertEqual(len(sig.verify(b"Local test", data, "demo")), 64)
            for doc, login in [
                (b"Changed", "demo"),
                (b"Local test", "other"),
                (b"Local test", "missing"),
            ]:
                with self.assertRaises(ValueError):
                    sig.verify(doc, data, login)

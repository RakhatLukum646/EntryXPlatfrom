"""Detached document signatures. Only public certs are configured in the bridge."""

import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
from tempfile import TemporaryDirectory


def verifier():
    exe = os.getenv("CRM_OPENSSL") or shutil.which("openssl")
    if not exe and os.name == "nt":
        exe = r"C:\Program Files\Git\usr\bin\openssl.exe"
    return exe if exe and Path(exe).is_file() else None


def settings(login):
    root = os.getenv("CRM_SIGNATURE_TRUST")
    if not root or not re.fullmatch(r"[a-zA-Z0-9_@.-]{1,128}", login) or not verifier():
        return None
    ca = Path(root) / "ca.pem"
    cert = Path(root) / (login + ".crt")
    return (ca, cert) if ca.is_file() and cert.is_file() else None


def verify(document, signature, login):
    config = settings(login)
    if not config:
        raise ValueError(
            "Нужны доверенный удостоверяющий центр и открытый сертификат сотрудника."
        )
    ca, cert = config
    with TemporaryDirectory() as temp:
        work = Path(temp)
        (work / "signature.der").write_bytes(signature)
        (work / "document").write_bytes(document)
        cmd = [
            verifier(),
            "cms",
            "-verify",
            "-binary",
            "-inform",
            "DER",
            "-in",
            "signature.der",
            "-content",
            "document",
            "-CAfile",
            str(ca.resolve()),
            "-no-CApath",
            "-signer",
            "signer.pem",
            "-out",
            "verified",
            "-verify_retcode",
        ]
        if os.getenv("CRM_OPENSSL_PROVIDER"):
            cmd.extend(
                [
                    "-provider",
                    os.environ["CRM_OPENSSL_PROVIDER"],
                    "-provider",
                    "default",
                ]
            )
        try:
            result = subprocess.run(cmd, cwd=temp, timeout=20, capture_output=True)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Не удалось запустить проверку ЭЦП") from exc
        if result.returncode or (work / "verified").read_bytes() != document:
            raise ValueError(
                "ЭЦП не подтверждена. Проверьте документ, срок сертификата и поддержку алгоритма."
            )
        raw = (work / "signer.pem").read_text(encoding="ascii")
        if raw.count("BEGIN CERTIFICATE") != 1 or ssl.PEM_cert_to_DER_cert(
            raw
        ) != ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii")):
            raise ValueError("Сертификат подписи не соответствует аккаунту")
        return hashlib.sha256(document).hexdigest()


def documents(engine, deal_id, step, folder):
    result = []
    for kind in dict.fromkeys(step.get("docs") or []):
        path = engine.doc_path(deal_id, kind, folder, step.get("truck"))
        if not path:
            raise ValueError("Не найден документ для подписи")
        result.append(path)
    if not result:
        raise ValueError("В задаче не указаны документы для подписи")
    return result


def save_verified(engine, row, step, body, folder, url, login):
    files = documents(engine, row[1], step, folder)
    signatures = body.get("signatures") or {}
    verified = []
    for path in files:
        identifier = path.name.partition("_")[0]
        blob = signatures.get(identifier) if isinstance(signatures, dict) else None
        if not isinstance(blob, str) or not 0 < len(blob) <= 2_000_000:
            raise ValueError("Подпишите актуальную версию каждого документа")
        signature = base64.b64decode(blob, validate=True)
        digest = verify(path.read_bytes(), signature, login)
        verified.append((identifier, digest, signature))
    for identifier, digest, signature in verified:
        name = f"{identifier}-{digest[:12]}.p7s"
        engine.save_files(
            row[1], row[0], "crm_signature", [(name, signature)], row[4], folder, url
        )
        engine.store.log(
            row[1],
            "field",
            f"{login} · ЭЦП проверена · документ {identifier} · SHA-256 {digest}",
        )

"""Exercise the Android JSON contract using a software ES256 credential."""

import hashlib
import json
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url as encode

import app as server
import ceremonies as wa


class FlowTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server, "DB_PATH", str(Path(directory) / "test.db")))
        self.enterContext(patch.dict("os.environ", {"SEED_DEMO_USER": "demo:demo-password"}))
        db = server.connect()
        try:
            server.initialize(db)
        finally:
            db.close()
        self.client = server.app.test_client()
        login = self.client.post("/api/login/password", json={"username": "demo", "password": "demo-password"})
        self.headers = {"Authorization": "Bearer " + login.json["token"]}
        self.origin = "android:apk-key-hash:" + encode(wa.CERTS[0])
        self.rp_hash = hashlib.sha256(wa.RP_ID.encode()).digest()

    def credential(self, raw_id, **response):
        return {"id": encode(raw_id), "rawId": encode(raw_id), "type": "public-key",
                "response": {k: encode(v) for k, v in response.items()}}

    def client_data(self, operation, options):
        return json.dumps({"type": "webauthn." + operation, "origin": self.origin,
                           "challenge": options["challenge"]}).encode()

    def register(self):
        path = "/api/restore/register/"
        begin = self.client.post(path + "begin", headers=self.headers).json
        options = begin["requestJson"]
        self.handle = options["user"]["id"]
        raw_id = secrets.token_bytes(32)
        key = ec.generate_private_key(ec.SECP256R1())
        pub = key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: pub.x.to_bytes(32), -3: pub.y.to_bytes(32)})
        flags = 0x40
        auth = self.rp_hash + bytes([flags]) + bytes(4 + 16) + len(raw_id).to_bytes(2) + raw_id + cose
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        payload = self.credential(raw_id, clientDataJSON=self.client_data("create", options),
                                  attestationObject=attestation)
        response = self.client.post(path + "finish", headers=self.headers,
                                    json={"ceremonyId": begin["ceremonyId"], "credential": payload})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["credentialId"], encode(raw_id))
        return raw_id, key

    def assertion(self, registered, flags=0):
        raw_id, key = registered
        begin = self.client.post("/api/restore/login/begin").json
        data = self.client_data("get", begin["requestJson"])
        auth = self.rp_hash + bytes([flags]) + bytes(4)
        signature = key.sign(auth + hashlib.sha256(data).digest(), ec.ECDSA(hashes.SHA256()))
        credential = self.credential(raw_id, authenticatorData=auth, clientDataJSON=data, signature=signature)
        credential["response"]["userHandle"] = self.handle
        return {"ceremonyId": begin["ceremonyId"], "credential": credential}

    def test_restore_is_single_use_even_for_concurrent_logins(self):
        registered = self.register()
        payloads = [self.assertion(registered) for _ in range(2)]

        def redeem(payload):
            return server.app.test_client().post("/api/restore/login/finish", json=payload)

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(redeem, payloads))
        self.assertCountEqual([r.status_code for r in responses], [200, 401])
        result = next(r.json for r in responses if r.status_code == 200)
        self.assertEqual(result["method"], "restore")
        self.assertEqual(result["revokedCredentialId"], encode(registered[0]))
        self.assertEqual(result["user"]["credentials"], [])

    def test_legacy_passkey_cannot_be_used_as_a_restore_key(self):
        registered = self.register()
        with server.app.app_context(), server.database() as db:
            db.execute("UPDATE credentials SET kind='passkey' WHERE id=?", (encode(registered[0]),))
        self.assertEqual(self.client.get("/api/me", headers=self.headers).json["credentials"], [])
        response = self.client.post("/api/restore/login/finish", json=self.assertion(registered))
        self.assertEqual(response.status_code, 401)

    def test_removed_passkey_routes(self):
        for action in ("register", "login"):
            for step in ("begin", "finish"):
                response = self.client.post(f"/api/passkey/{action}/{step}", headers=self.headers)
                self.assertEqual(response.status_code, 404)

    def test_restore_replacement_and_revocation(self):
        old = self.register()
        self.register()
        result = self.client.post("/api/restore/login/finish", json=self.assertion(old))
        self.assertEqual(result.status_code, 401)
        self.assertEqual(self.client.post("/api/restore/revoke", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/me", headers=self.headers).json["credentials"], [])

    def test_invalid_restore_signature_consumes_only_the_challenge(self):
        key = self.register()
        payload = self.assertion(key)
        original = payload["credential"]["response"]["signature"]
        payload["credential"]["response"]["signature"] = encode(b"invalid")
        path = "/api/restore/login/finish"
        self.assertEqual(self.client.post(path, json=payload).status_code, 401)
        payload["credential"]["response"]["signature"] = original
        self.assertEqual(self.client.post(path, json=payload).status_code, 400)
        self.assertEqual(self.client.post(path, json=self.assertion(key)).status_code, 200)

    def test_password_account_and_logout(self):
        account = {"username": "alice", "password": "alice-password"}
        self.assertEqual(self.client.post("/api/signup", json=account).status_code, 200)
        self.assertEqual(self.client.post("/api/signup", json=account).status_code, 409)
        account["password"] = "incorrect"
        self.assertEqual(self.client.post("/api/login/password", json=account).status_code, 401)
        self.assertEqual(self.client.post("/api/logout", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/me", headers=self.headers).status_code, 401)

    def test_restore_checks_origin_and_rp_id(self):
        key = self.register()
        for name, value in (("origin", "https://other.example"), ("rp_hash", bytes(32))):
            with self.subTest(name=name), patch.object(self, name, value):
                result = self.client.post("/api/restore/login/finish", json=self.assertion(key))
                self.assertEqual(result.status_code, 401)


if __name__ == "__main__":
    unittest.main()

"""WebAuthn options and verification shared by the two credential kinds."""

import hashlib
import json
import os

from webauthn import (
    base64url_to_bytes, generate_authentication_options, generate_registration_options,
    options_to_json, verify_authentication_response, verify_registration_response,
)
from webauthn.helpers import (
    bytes_to_base64url, decode_credential_public_key, decoded_public_key_to_cryptography,
    parse_authentication_credential_json, parse_authenticator_data, parse_backup_flags,
    parse_client_data_json, verify_signature,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
    ResidentKeyRequirement, UserVerificationRequirement,
)

RP_ID = os.getenv("RP_ID", "localhost")
RP_NAME = os.getenv("RP_NAME", "Zero-Tap Sign-In Demo")
PACKAGE = os.getenv("ANDROID_PACKAGE_NAME", "com.github.jmatsu.zerotap")
DEBUG_CERT = "F9:C6:63:E4:37:EC:EE:B3:A1:F5:D9:38:70:21:7F:6B:42:E4:73:C5:2E:D9:09:34:CA:1A:52:3B:AD:33:52:14"


def signing_certificates():
    fingerprints = []
    for value in os.getenv("ANDROID_CERT_FINGERPRINTS", DEBUG_CERT).split(","):
        digest = bytes.fromhex(value.strip().replace(":", ""))
        if len(digest) != 32:
            raise ValueError("Expected a SHA-256 signing certificate fingerprint")
        fingerprints.append(digest)
    return fingerprints


CERTS = signing_certificates()
ORIGINS = [f"https://{RP_ID}"]
if RP_ID == "localhost":
    ORIGINS.extend(["http://localhost", "http://localhost:8080"])
for cert in CERTS:
    for prefix in ("android:apk-key-hash:", "android:apk-key-hash-sha256:"):
        ORIGINS.append(prefix + bytes_to_base64url(cert))
ORIGINS.extend(o.strip() for o in os.getenv("EXTRA_ORIGINS", "").split(",") if o.strip())
REQUIRE_RESTORE_UP = os.getenv("RESTORE_REQUIRE_USER_PRESENCE", "").lower() in ("1", "true", "t")


def begin(kind, user, excluded_ids):
    uv = (UserVerificationRequirement.REQUIRED if kind == "passkey"
          else UserVerificationRequirement.DISCOURAGED)
    if user is None:
        options = generate_authentication_options(rp_id=RP_ID, user_verification=uv)
    else:
        options = generate_registration_options(
            rp_id=RP_ID, rp_name=RP_NAME, user_id=user["id"],
            user_name=user["username"], user_display_name=user["display_name"],
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                require_resident_key=True, user_verification=uv,
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(i))
                                 for i in excluded_ids],
        )
    return json.loads(options_to_json(options))


def check_client_context(credential):
    data = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
    if data.get("crossOrigin", False) is not False or "topOrigin" in data:
        raise ValueError("Unexpected cross-origin credential")


def register(kind, challenge, credential):
    check_client_context(credential)
    verified = verify_registration_response(
        credential=credential, expected_rp_id=RP_ID, expected_origin=ORIGINS,
        expected_challenge=challenge, require_user_presence=kind == "passkey",
        require_user_verification=kind == "passkey",
    )
    if bytes_to_base64url(verified.credential_id) != credential["id"]:
        raise ValueError("Unexpected attested credential ID")
    return verified


def authenticate(kind, challenge, credential, owner_id, public_key, counter, backup_eligible):
    check_client_context(credential)
    assertion = parse_authentication_credential_json(credential)
    response = assertion.response
    if response.user_handle is not None and response.user_handle != owner_id:
        raise ValueError("Unexpected user handle")
    if kind == "passkey" or REQUIRE_RESTORE_UP:
        verified = verify_authentication_response(
            credential=assertion, expected_rp_id=RP_ID, expected_origin=ORIGINS,
            expected_challenge=challenge, credential_public_key=public_key,
            credential_current_sign_count=counter, require_user_verification=kind == "passkey",
        )
        if (verified.credential_device_type == "multi_device") != backup_eligible:
            raise ValueError("Credential backup eligibility changed")
        return verified.new_sign_count

    # The library's ordinary assertion verifier always requires user presence.
    # Android restores silently. Verify the original signed bytes with its COSE helpers.
    client = parse_client_data_json(response.client_data_json)
    auth = parse_authenticator_data(response.authenticator_data)
    if assertion.id != bytes_to_base64url(assertion.raw_id) or assertion.type != "public-key":
        raise ValueError("Unexpected credential ID or type")
    if client.type != "webauthn.get" or client.challenge != challenge or client.origin not in ORIGINS:
        raise ValueError("Unexpected restore client data")
    if auth.rp_id_hash != hashlib.sha256(RP_ID.encode()).digest():
        raise ValueError("Unexpected RP ID")
    parse_backup_flags(auth.flags)
    if auth.flags.be != backup_eligible:
        raise ValueError("Credential backup eligibility changed")
    if (counter or auth.sign_count) and auth.sign_count <= counter:
        raise ValueError("Invalid signature counter")
    key = decode_credential_public_key(public_key)
    verify_signature(
        public_key=decoded_public_key_to_cryptography(key), signature_alg=key.alg,
        signature=response.signature,
        data=response.authenticator_data + hashlib.sha256(response.client_data_json).digest(),
    )
    return auth.sign_count

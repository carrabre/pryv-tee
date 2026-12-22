"""Release policy signing for pryv.sealed.v1 (local test keys only; the KMS path is never executed)."""

from __future__ import annotations

import base64
import hashlib
import json
import stat
import time

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, mldsa

from scripts.nitro import sign_sealed_policy as policy_tool

EPOCH = "fedcba9876543210fedcba9876543210"
PCRS = {name: hashlib.sha384(name.encode()).hexdigest() for name in ("PCR0", "PCR1", "PCR2", "PCR8")}
DAY_MS = policy_tool.DAY_MS


def _manifest(tmp_path, epoch=EPOCH, pcrs=PCRS):
    """A release-manifest.json in its own directory with both detached signatures, as
    build_release_artifacts.sh writes them, made with local manifest test keys."""
    tag = hashlib.sha256(json.dumps([epoch, pcrs], sort_keys=True).encode()).hexdigest()[:12]
    path = tmp_path / "releases" / tag / "release-manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 2, "release": {"securityEpoch": epoch},
                                "measurements": dict(pcrs)}))
    signer = policy_tool.LocalSigners.load_or_create(tmp_path / "manifest-keys")
    mldsa_sig, ecdsa_sig = signer.sign(path.read_bytes())
    (path.parent / "release-manifest.mldsa.sig").write_bytes(mldsa_sig)
    (path.parent / "release-manifest.sig").write_bytes(ecdsa_sig)
    (tmp_path / "manifest-signers.json").write_text(json.dumps(signer.public()))
    return path


def _sign_command(tmp_path):
    return ["sign", "--manifest-signers", str(tmp_path / "manifest-signers.json")]


def _sign(tmp_path, *extra, sequence="7", name="envelope.json", manifests=None):
    out = tmp_path / name
    history = () if "--previous" in extra else ("--first",)
    sources = [arg for path in (manifests or [_manifest(tmp_path)]) for arg in ("--manifest", str(path))]
    assert policy_tool.main([*_sign_command(tmp_path), *sources, "--sequence", sequence,
                             "--test-keys", str(tmp_path / "keys"), "--output", str(out), *history, *extra]) == 0
    signers = tmp_path / "signers.json"
    assert policy_tool.main(["signers", "--test-keys", str(tmp_path / "keys"), "--output", str(signers)]) == 0
    return json.loads(out.read_text()), json.loads(signers.read_text())


def _signed(tmp_path, policy: dict) -> dict:
    """Envelope for arbitrary policy JSON, signed with the test keys (to probe the verifier)."""
    data = json.dumps(policy, separators=(",", ":")).encode()
    mldsa_sig, ecdsa_sig = policy_tool.LocalSigners.load_or_create(tmp_path / "keys").sign(
        policy_tool.policy_message(data))
    return {"v": 1, "policy": base64.b64encode(data).decode(), "mldsa65": base64.b64encode(mldsa_sig).decode(),
            "ecdsaP384": base64.b64encode(ecdsa_sig).decode()}


def test_sign_produces_spec_envelope_verifiable_with_independent_checks(tmp_path, capsys):
    envelope, signers = _sign(tmp_path)
    assert set(envelope) == {"v", "policy", "mldsa65", "ecdsaP384"} and envelope["v"] == 1
    policy_bytes = base64.b64decode(envelope["policy"])
    policy = json.loads(policy_bytes)
    assert list(policy) == ["type", "sequence", "issuedAt", "expiresAt", "releases"]
    assert policy["type"] == "pryv.sealed-policy.v1" and policy["sequence"] == 7
    assert policy["expiresAt"] - policy["issuedAt"] == 14 * DAY_MS  # default and maximum lifetime
    assert policy["releases"] == [{"epoch": EPOCH, "pcr0": PCRS["PCR0"], "pcr1": PCRS["PCR1"], "pcr2": PCRS["PCR2"],
                                   "pcr8": PCRS["PCR8"], "notAfter": policy["expiresAt"]}]
    message = b"pryv.sealed-policy.v1\x00" + hashlib.sha384(policy_bytes).digest()
    mldsa_key = base64.b64decode(signers["mldsa65"])
    point = base64.b64decode(signers["ecdsaP384"])
    assert len(mldsa_key) == 1952 and len(point) == 97 and point[0] == 4
    mldsa.MLDSA65PublicKey.from_public_bytes(mldsa_key).verify(base64.b64decode(envelope["mldsa65"]), message, b"")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), point).verify(
        base64.b64decode(envelope["ecdsaP384"]), message, ec.ECDSA(hashes.SHA384()))
    assert "TEST signer keys" in capsys.readouterr().err
    (tmp_path / "e.json").write_text(json.dumps(envelope))
    (tmp_path / "s.json").write_text(json.dumps(signers))
    assert policy_tool.main(["verify", "--envelope", str(tmp_path / "e.json"), "--signers", str(tmp_path / "s.json")]) == 0
    assert json.loads(capsys.readouterr().out)["sequence"] == 7


def test_test_keys_are_private_and_reused(tmp_path):
    first = policy_tool.LocalSigners.load_or_create(tmp_path / "keys").public()
    assert policy_tool.LocalSigners.load_or_create(tmp_path / "keys").public() == first
    assert stat.S_IMODE((tmp_path / "keys" / "sealed-policy-test-signers.json").stat().st_mode) == 0o600


def test_verification_rejects_tampering_wrong_signers_expiry_and_strict_json(tmp_path):
    envelope, signers = _sign(tmp_path)
    now = int(time.time() * 1000)
    policy = json.loads(base64.b64decode(envelope["policy"]))
    assert policy_tool.verify_envelope(envelope, signers, now)["sequence"] == 7

    def reject(env=envelope, keys=signers, at=now):
        with pytest.raises(policy_tool.PolicyError):
            policy_tool.verify_envelope(env, keys, at)

    altered = json.dumps({**policy, "sequence": 8}, separators=(",", ":")).encode()
    reject({**envelope, "policy": base64.b64encode(altered).decode()})
    raw = bytearray(base64.b64decode(envelope["policy"]))
    raw[-2] ^= 1
    reject({**envelope, "policy": base64.b64encode(bytes(raw)).decode()})
    reject({**envelope, "mldsa65": envelope["mldsa65"][:-8] + "AAAAAAA="})
    reject({**envelope, "ecdsaP384": envelope["mldsa65"]})
    reject({**envelope, "extra": 1})
    reject({**envelope, "v": True})
    other = policy_tool.LocalSigners.load_or_create(tmp_path / "other").public()
    reject(keys={**signers, "mldsa65": other["mldsa65"]})
    reject(keys={**signers, "ecdsaP384": other["ecdsaP384"]})
    reject(at=policy["expiresAt"])
    duplicate = (b'{"type":"pryv.sealed-policy.v1","type":"x","sequence":1,"issuedAt":1,'
                 b'"expiresAt":9999999999999,"releases":[]}')
    signer = policy_tool.LocalSigners.load_or_create(tmp_path / "keys")
    mldsa_sig, ecdsa_sig = signer.sign(policy_tool.policy_message(duplicate))
    reject({"v": 1, "policy": base64.b64encode(duplicate).decode(), "mldsa65": base64.b64encode(mldsa_sig).decode(),
            "ecdsaP384": base64.b64encode(ecdsa_sig).decode()})
    for bad in (
        {**policy, "extra": 1},
        {**policy, "releases": [{**policy["releases"][0], "pcr8": "0" * 96}]},
        {**policy, "releases": [{**policy["releases"][0], "epoch": EPOCH.upper()}]},
        {**policy, "sequence": "7"},
        {**policy, "sequence": 2**53},  # clients only accept JavaScript safe integers
    ):
        reject(_signed(tmp_path, bad))
    # As in the clients, an empty release list is valid and approves nothing (revoke everything).
    assert policy_tool.verify_envelope(_signed(tmp_path, {**policy, "releases": []}), signers, now)["releases"] == []


def test_releases_must_have_distinct_pcrs(tmp_path, capsys):
    _, signers = _sign(tmp_path)
    now = int(time.time() * 1000)
    release = {"epoch": EPOCH, "pcr0": PCRS["PCR0"], "pcr1": PCRS["PCR1"], "pcr2": PCRS["PCR2"],
               "pcr8": PCRS["PCR8"], "notAfter": now + DAY_MS}
    policy = {"type": "pryv.sealed-policy.v1", "sequence": 9, "issuedAt": now, "expiresAt": now + DAY_MS}
    same_pcrs_other_epoch = {**release, "epoch": "1" * 32}
    with pytest.raises(policy_tool.PolicyError, match="same PCR"):
        policy_tool.verify_envelope(_signed(tmp_path, {**policy, "releases": [release, same_pcrs_other_epoch]}),
                                    signers, now)
    with pytest.raises(policy_tool.PolicyError, match="same PCR"):
        policy_tool.build_policy([release, release], sequence=9, issued_at_ms=now, expires_at_ms=now + DAY_MS)
    one_pcr_differs = {**release, "pcr2": hashlib.sha384(b"other image").hexdigest()}
    assert len(policy_tool.verify_envelope(_signed(tmp_path, {**policy, "releases": [release, one_pcr_differs]}),
                                           signers, now)["releases"]) == 2
    # Through the CLI: the same measurements under another epoch, or the same manifest twice.
    rebuilt = _manifest(tmp_path, epoch="1" * 32)
    for manifests in ([_manifest(tmp_path), rebuilt], [_manifest(tmp_path), _manifest(tmp_path)]):
        sources = [arg for path in manifests for arg in ("--manifest", str(path))]
        assert policy_tool.main([*_sign_command(tmp_path), *sources, "--sequence", "10", "--first",
                                 "--test-keys", str(tmp_path / "keys")]) == 1
    assert "share the same PCR0/1/2/8" in capsys.readouterr().err
    other = _manifest(tmp_path, epoch="2" * 32, pcrs={**PCRS, "PCR0": hashlib.sha384(b"next build").hexdigest()})
    envelope, _ = _sign(tmp_path, sequence="11", name="two.json", manifests=[_manifest(tmp_path), other])
    assert len(json.loads(base64.b64decode(envelope["policy"]))["releases"]) == 2


def test_policy_lifetime_is_capped_at_14_days(tmp_path, capsys):
    _, signers = _sign(tmp_path)
    now = int(time.time() * 1000)
    release = {"epoch": EPOCH, "pcr0": PCRS["PCR0"], "pcr1": PCRS["PCR1"], "pcr2": PCRS["PCR2"],
               "pcr8": PCRS["PCR8"], "notAfter": now + DAY_MS}

    def policy(issued_at, expires_at):
        return {"type": "pryv.sealed-policy.v1", "sequence": 9, "issuedAt": issued_at, "expiresAt": expires_at,
                "releases": [release]}

    assert policy_tool.verify_envelope(_signed(tmp_path, policy(now, now + 14 * DAY_MS)), signers, now)
    for issued_at, expires_at in ((now, now + 14 * DAY_MS + 1), (now + DAY_MS, now + DAY_MS - 1)):
        with pytest.raises(policy_tool.PolicyError):
            policy_tool.verify_envelope(_signed(tmp_path, policy(issued_at, expires_at)), signers, now)
    for days in ("15", "0"):
        assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", "1", "--first",
                                 "--valid-days", days, "--test-keys", str(tmp_path / "keys")]) == 1
    assert "between 1 and 14" in capsys.readouterr().err
    with pytest.raises(policy_tool.PolicyError):
        policy_tool.build_policy([release], sequence=1, issued_at_ms=now, expires_at_ms=now + 15 * DAY_MS)


def test_previous_or_first_is_required_and_the_sequence_must_grow(tmp_path, capsys):
    base = [*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", "7", "--test-keys", str(tmp_path / "keys")]
    first, _ = _sign(tmp_path, sequence="7", name="first.json")
    previous = str(tmp_path / "first.json")
    for flags in ((), ("--first", "--previous", previous)):  # neither, or both
        with pytest.raises(SystemExit) as exit_info:
            policy_tool.main([*base, *flags])
        assert exit_info.value.code == 2
    capsys.readouterr()
    for sequence in ("7", "6"):
        assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", sequence,
                                 "--previous", previous, "--test-keys", str(tmp_path / "keys")]) == 1
        assert "higher than the previous 7" in capsys.readouterr().err
    second, _ = _sign(tmp_path, "--previous", previous, sequence="8", name="second.json")
    assert json.loads(base64.b64decode(second["policy"]))["sequence"] == 8
    # An expired earlier policy still counts, and its signatures are not needed (signer rotation).
    now = int(time.time() * 1000)
    expired = _signed(tmp_path / "rotated", {**json.loads(base64.b64decode(first["policy"])), "sequence": 20,
                                             "issuedAt": now - 20 * DAY_MS, "expiresAt": now - 10 * DAY_MS})
    (tmp_path / "expired.json").write_text(json.dumps(expired))
    assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", "20", "--previous",
                             str(tmp_path / "expired.json"), "--test-keys", str(tmp_path / "keys")]) == 1
    (tmp_path / "broken.json").write_text(json.dumps({**first, "policy": "not base64!"}))
    assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", "99", "--previous",
                             str(tmp_path / "broken.json"), "--test-keys", str(tmp_path / "keys")]) == 1


def test_manifest_and_argument_validation(tmp_path, capsys):
    bad_pcr = _manifest(tmp_path, epoch="1" * 32, pcrs={**PCRS, "PCR8": "0" * 96})
    assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(bad_pcr), "--sequence", "1", "--first",
                             "--test-keys", str(tmp_path / "keys")]) == 1
    assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", "1", "--first"]) == 1
    assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(_manifest(tmp_path)), "--sequence", "1", "--first",
                             "--test-keys", str(tmp_path / "keys"), "--kms-mldsa-key-id", "k"]) == 1
    with pytest.raises(policy_tool.PolicyError):
        policy_tool.KmsSigners("same", "same", "us-east-1")
    errors = capsys.readouterr().err
    assert "a signer is required" in errors and "not both" in errors


def test_sign_reads_only_manifests_signed_by_the_pinned_manifest_keys(tmp_path, capsys):
    manifest = _manifest(tmp_path)
    command = [*_sign_command(tmp_path), "--manifest", str(manifest), "--sequence", "1", "--first",
               "--test-keys", str(tmp_path / "keys")]
    assert policy_tool.main(command) == 0
    capsys.readouterr()
    original = manifest.read_bytes()
    manifest.write_bytes(original.replace(b'"schemaVersion": 2', b'"schemaVersion":2'))  # same JSON
    assert policy_tool.main(command) == 1
    manifest.write_bytes(original)
    for name in ("release-manifest.sig", "release-manifest.mldsa.sig"):
        signature = manifest.parent / name
        good = signature.read_bytes()
        signature.unlink()
        assert policy_tool.main(command) == 1
        signature.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
        assert policy_tool.main(command) == 1
        signature.write_bytes(good)
    assert "signatures did not verify" in capsys.readouterr().err
    # Keys other than the pinned manifest signers (here the policy signers) are refused.
    policy_signers = tmp_path / "policy-signers.json"
    assert policy_tool.main(["signers", "--test-keys", str(tmp_path / "keys"), "--output", str(policy_signers)]) == 0
    assert policy_tool.main(["sign", "--manifest-signers", str(policy_signers), *command[3:]]) == 1
    assert policy_tool.main(command) == 0
    with pytest.raises(SystemExit) as exit_info:  # --manifest-signers is mandatory
        policy_tool.main(["sign", *command[3:]])
    assert exit_info.value.code == 2


def test_every_change_of_the_approved_releases_has_to_be_named(tmp_path, capsys):
    running, new = (_manifest(tmp_path, epoch, {name: hashlib.sha384((epoch + name).encode()).hexdigest() for name in PCRS})
                    for epoch in ("a" * 32, "b" * 32))
    _sign(tmp_path, sequence="1", name="1.json", manifests=[running])
    assert f"added: {'a' * 32}" in capsys.readouterr().err

    def sign(sequence, previous, manifests, *flags):
        out = tmp_path / f"{sequence}.json"
        sources = [arg for path in manifests for arg in ("--manifest", str(path))]
        code = policy_tool.main([*_sign_command(tmp_path), *sources, "--sequence", str(sequence), "--previous",
                                 str(tmp_path / f"{previous}.json"), "--test-keys", str(tmp_path / "keys"), "--output", str(out), *flags])
        error = capsys.readouterr().err
        assert out.exists() == (code == 0)  # nothing is signed for an unnamed change
        return code, error

    code, error = sign(2, 1, [running, new])
    assert code == 1 and "--add" in error and "b" * 32 in error
    code, error = sign(2, 1, [running, new], "--add", "b" * 32)
    assert code == 0 and f"kept: {'a' * 32}" in error and f"added: {'b' * 32}" in error
    # One --manifest was forgotten: the running release would stop working for every client.
    code, error = sign(3, 2, [new])
    assert code == 1 and "--remove" in error and "a" * 32 in error
    assert sign(3, 2, [new], "--remove", "b" * 32)[0] == 1  # not that one
    assert sign(3, 2, [new], "--remove", "a" * 32)[0] == 0
    # An old --manifest is still in the command: the revoked release would be back.
    assert sign(4, 3, [running, new])[0] == 1
    assert sign(4, 3, [new])[0] == 0  # the same releases for another 14 days
    envelope = json.loads((tmp_path / "4.json").read_text())
    assert [release["epoch"] for release in json.loads(base64.b64decode(envelope["policy"]))["releases"]] == ["b" * 32]
    assert policy_tool.main([*_sign_command(tmp_path), "--manifest", str(new), "--sequence", "5", "--first", "--add", "b" * 32,
                             "--test-keys", str(tmp_path / "keys")]) == 1  # there is nothing to compare with

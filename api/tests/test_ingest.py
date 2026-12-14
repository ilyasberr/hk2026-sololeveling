"""Tests unitaires des contrôles d'ingestion (sans base ni réseau).

Depuis le dossier d'équipe :  python -m pytest api/tests -q
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import ingest  # noqa: E402
from app.ingest import Rejected  # noqa: E402


def _corpus() -> Path:
    env = os.environ.get("HK_KIT_CORPUS")
    if env:
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        for candidate in parent.glob("*/KIT/sample-corpus"):
            return candidate
    pytest.skip("KIT/sample-corpus introuvable : définir HK_KIT_CORPUS")


@pytest.fixture()
def batch() -> dict:
    return json.loads((_corpus() / "01-normal-batch.json").read_text(encoding="utf-8"))


def structure_code(body, raw: bytes | None = None):
    raw = json.dumps(body).encode() if raw is None else raw
    try:
        ingest.check_structure(body, raw)
        return "ok"
    except Rejected as rejected:
        assert rejected.cause == "structure"
        return rejected.code


# --- contrôle 1 : structure ------------------------------------------------------------

def test_lot_du_corpus_a_une_structure_valide(batch):
    assert structure_code(batch) == "ok"


@pytest.mark.parametrize("mutate", [
    pytest.param(lambda b: b.pop("signature"), id="champ manquant"),
    pytest.param(lambda b: b.update(extra=1), id="champ en trop"),
    pytest.param(lambda b: b.update(logs=[]), id="0 événement"),
    pytest.param(lambda b: b.update(logs=b["logs"] * 51), id="510 événements"),
    pytest.param(lambda b: b.update(batch_id="pas-un-uuid"), id="batch_id invalide"),
    pytest.param(lambda b: b.update(created_at="2026-01-15T10:00:00"), id="date sans fuseau"),
    pytest.param(lambda b: b.update(created_at="2026-02-30T10:00:00Z"), id="30 février"),
    pytest.param(lambda b: b.update(created_at="2026-12-31T23:59:60Z"), id="seconde 60"),
    pytest.param(lambda b: b.update(payload_hash=b["payload_hash"].upper()), id="hash en majuscules"),
    pytest.param(lambda b: b.update(public_key="%%%" * 30), id="clé hors base64"),
    pytest.param(lambda b: b.update(pow_nonce=13.0), id="nonce flottant"),
    pytest.param(lambda b: b.update(pow_nonce=True), id="nonce booléen"),
    pytest.param(lambda b: b.update(pow_nonce=-1), id="nonce négatif"),
    pytest.param(lambda b: b.update(pow_nonce=2**63), id="nonce hors bigint"),
    pytest.param(lambda b: b.update(pow_difficulty=7), id="difficulté 7"),
    pytest.param(lambda b: b.update(pow_challenge="court"), id="défi trop court"),
    pytest.param(lambda b: b.update(logs={"a": 1}), id="logs n'est pas une liste"),
    pytest.param(lambda b: b["logs"][0].pop("free_text"), id="événement incomplet"),
    pytest.param(lambda b: b["logs"][0].update(extra="x"), id="événement avec champ en trop"),
    pytest.param(lambda b: b["logs"][0].update(log_id="x"), id="log_id invalide"),
    pytest.param(lambda b: b["logs"][0].update(status="200"), id="status en texte"),
    pytest.param(lambda b: b["logs"][0].update(status=True), id="status booléen"),
    pytest.param(lambda b: b["logs"][0].update(status=600), id="status 600"),
    pytest.param(lambda b: b["logs"][0].update(source_type="ftp"), id="source_type inconnu"),
    pytest.param(lambda b: b["logs"][0].update(source_type=["http"]), id="source_type liste"),
    pytest.param(lambda b: b["logs"][0].update(event_type={"x": 1}), id="event_type objet"),
    pytest.param(lambda b: b["logs"][0].update(free_text="x" * 4097), id="free_text trop long"),
    pytest.param(lambda b: b["logs"][0].update(actor=""), id="actor vide"),
    pytest.param(lambda b: b["logs"][0].update(timestamp="hier"), id="timestamp invalide"),
])
def test_structure_refusee_en_422(batch, mutate):
    mutate(batch)
    assert structure_code(batch) == 422


def test_corps_non_json_ou_non_objet():
    for raw in (b"", b"pas du json", b"[1,2]", b"\xff\xfe", b'"texte"'):
        assert structure_code(ingest.decode_body(raw), raw) == 422


def test_nan_refuse(batch):
    raw = json.dumps(batch).replace('"status": 200', '"status": NaN', 1).encode()
    assert ingest.decode_body(raw) is None


def test_surrogate_isole_refuse(batch):
    batch["logs"][0]["free_text"] = "\ud800"
    raw = json.dumps(batch).encode()               # json.dumps l'écrit « \ud800 »
    body = ingest.decode_body(raw)
    assert structure_code(body, raw) == 422


def test_emoji_echappe_accepte(batch):
    batch["logs"][0]["free_text"] = "ok \U0001F600"
    raw = json.dumps(batch).encode()               # paire de surrogates valide
    assert structure_code(ingest.decode_body(raw), raw) == "ok"


def test_corps_trop_gros():
    assert ingest.decode_body(b" " * (ingest.MAX_BODY_BYTES + 1)) is None


def test_dates_acceptees():
    for value in ("2026-12-14T10:00:00Z", "2026-12-14t10:00:00z", "2026-12-14T10:00:00.123456789Z",
                  "2026-12-14T10:00:00+02:00"):
        assert ingest.parse_datetime(value) is not None, value


# --- fenêtre PoW -------------------------------------------------------------------------

def test_fenetre_pow_seuil_et_retour():
    window = ingest.PowWindow()
    window.add(20_000, now=100.0)
    assert window.current(now=100.0) == (20_000, 6)          # 20 000 : encore 6 bits
    window.add(500, now=100.5)
    assert window.current(now=100.5) == (20_500, 8)          # au-delà : 8 bits
    assert window.current(now=101.2) == (500, 6)             # le premier lot est sorti
    assert window.current(now=101.6) == (0, 6)               # retour à 6 sans nouveau lot


# --- contrôle 2 : preuve de travail ----------------------------------------------------

DEV_FP = "d1c90cffe462bc92086e78e181b40a7f3b83435ce1d95ac2df8ce6ba4149adba"


def test_pow_valide_a_6_bits(batch):
    ingest.check_pow(batch, 6)                       # lot du corpus : 6 bits atteints


def test_pow_nonce_faux_refuse_en_429(batch):
    from app import hklib
    while hklib.pow_ok(batch["pow_challenge"], batch["payload_hash"], batch["pow_nonce"], 6):
        batch["pow_nonce"] += 1
    with pytest.raises(Rejected) as info:
        ingest.check_pow(batch, 6)
    assert (info.value.code, info.value.cause) == (429, "pow")


def test_pow_exige_8_bits_au_dela_du_seuil(batch):
    from app import hklib
    bits = lambda n: hklib.leading_zero_bits(hklib.pow_digest(batch["pow_challenge"], batch["payload_hash"], n))
    batch["pow_nonce"] = next(n for n in range(10**7) if bits(n) in (6, 7))   # suffit à 6, pas à 8
    window = ingest.PowWindow()
    window.add(20_000, now=0.0)
    ingest.check_pow(batch, ingest.required_pow_bits(window.current(now=0.0)[0]))   # 20 000 : 6 bits
    window.add(1, now=0.0)
    with pytest.raises(Rejected) as info:            # 20 001 : 8 bits exigés
        ingest.check_pow(batch, ingest.required_pow_bits(window.current(now=0.0)[0]))
    assert info.value.code == 429


def test_pow_ignore_la_difficulte_annoncee(batch):
    batch["pow_difficulty"] = 8                      # annoncer 8 ne dispense de rien, ni n'exige plus
    ingest.check_pow(batch, 6)


# --- contrôle 3 : hash ---------------------------------------------------------------------

def test_hash_du_corpus_conforme_et_octets_identiques_a_hklib(batch):
    from app import hklib
    canon, payload = ingest.check_payload_hash(batch)
    assert payload == hklib.canonical_json(batch["logs"])
    assert [hashlib_sha(c) for c in canon] == [leaf.hex() for leaf in hklib.merkle_leaves(batch["logs"])]


def hashlib_sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("mutate", [
    pytest.param(lambda b: b["logs"][0].update(status=599), id="valeur modifiée"),
    pytest.param(lambda b: b["logs"].reverse(), id="ordre des événements inversé"),
    pytest.param(lambda b: b["logs"].pop(), id="événement retiré"),
    pytest.param(lambda b: b["logs"][0].update(free_text=b["logs"][0]["free_text"] + " "), id="espace ajouté"),
])
def test_contenu_modifie_refuse_en_422(batch, mutate):
    mutate(batch)
    with pytest.raises(Rejected) as info:
        ingest.check_payload_hash(batch)
    assert (info.value.code, info.value.cause) == (422, "hash")


def test_accents_non_echappes_comme_le_generateur(batch):
    from app import hklib
    batch["logs"][0]["free_text"] = "Échec d’authentification"
    batch["payload_hash"] = hklib.payload_hash(batch["logs"])
    ingest.check_payload_hash(batch)


# --- contrôle 4 : clé -----------------------------------------------------------------------

def test_cle_dev_acceptee(batch):
    assert ingest.check_key(batch, DEV_FP) == DEV_FP


@pytest.mark.parametrize("public_key", [
    pytest.param("MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE" + "A" * 88, id="autre clé bien formée"),
    pytest.param("A" * 81, id="base64 mal paddé"),
    pytest.param("AAAA" * 21, id="octets qui ne sont pas une clé"),
])
def test_autre_cle_refusee_en_403(batch, public_key):
    batch["public_key"] = public_key
    with pytest.raises(Rejected) as info:
        ingest.check_key(batch, DEV_FP)
    assert (info.value.code, info.value.cause) == (403, "key")


def test_empreinte_attendue_vide_refuse_tout(batch):
    with pytest.raises(Rejected):
        ingest.check_key(batch, "")


# --- contrôle 5 : signature ------------------------------------------------------------------

def _check_signature(batch):
    ingest.check_key(batch, DEV_FP)
    _, payload = ingest.check_payload_hash(batch)
    ingest.check_signature(batch, payload)


def test_signature_du_corpus_valide(batch):
    _check_signature(batch)


def test_meme_verdict_que_hklib_sur_tout_le_corpus():
    from app import hklib
    for path in sorted(_corpus().glob("0*.json")):
        b = json.loads(path.read_text(encoding="utf-8"))
        if hklib.payload_hash(b["logs"]) != b["payload_hash"]:
            continue
        expected = hklib.verify_signature(hklib.load_public_key(b["public_key"]), b["logs"], b["signature"])
        try:
            _check_signature(b)
            got = True
        except Rejected:
            got = False
        assert got == expected, path.name


@pytest.mark.parametrize("signature", [
    pytest.param("A" * 81, id="base64 mal paddé"),
    pytest.param("AAAA" * 24, id="octets qui ne sont pas du DER"),
])
def test_signature_illisible_refusee_en_403(batch, signature):
    batch["signature"] = signature
    with pytest.raises(Rejected) as info:
        _check_signature(batch)
    assert (info.value.code, info.value.cause) == (403, "signature")


def test_corpus_04_signature_invalide():
    b = json.loads((_corpus() / "04-invalid-signature-batch.json").read_text(encoding="utf-8"))
    with pytest.raises(Rejected) as info:
        _check_signature(b)
    assert info.value.cause == "signature"


# --- contrôle 6 : horloge --------------------------------------------------------------------

@pytest.mark.parametrize("offset, accepted", [
    (0, True), (-119.999, True), (119.999, True),
    (-120, False), (120, False), (-300, False), (300, False),
])
def test_fenetre_de_120_secondes(offset, accepted):
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    created = now + timedelta(seconds=offset)
    if accepted:
        ingest.check_clock(created, now=now)
    else:
        with pytest.raises(Rejected) as info:
            ingest.check_clock(created, now=now)
        assert (info.value.code, info.value.cause) == (422, "clock")


def test_fuseau_decale_compte_en_utc():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    ingest.check_clock(ingest.parse_datetime("2026-12-14T14:00:30+02:00"), now=now)   # 30 s d'écart


# --- octets identiques à hklib : canonicalisation et Merkle ----------------------------------

def _all_corpus_events():
    events = []
    for path in sorted(_corpus().glob("0*.json")):
        events += json.loads(path.read_text(encoding="utf-8"))["logs"]
    return events


PIEGES = [
    {"b": "é\u2028\u2029\x00\x1f\"\\/", "a": [1, -0.0, 1e300, 1.5e-7, None, True, False], "c": {"z": 1, "é": 2, "A": 3}},
    {"emoji": "\U0001F600", "cjk": "漢字", "rtl": "\u202e", "bom": "\ufeff"},
    {"n": 2**63 - 1, "neg": -(2**63), "big": 10**30, "zero": 0},
    {"": "", " ": " ", "nested": [[[]], {}, [{"x": []}]]},
    {"free_text": "x" * 4096, "status": 599},
]


def test_canonicalisation_octets_identiques_a_hklib():
    from app import hklib
    values = _all_corpus_events() + PIEGES
    for value in values:
        assert ingest.canonical_event(value) == hklib.canonical_json(value), value
    assert b"[" + b",".join(ingest.canonical_event(v) for v in values) + b"]" == hklib.canonical_json(values)


def test_canonicalisation_aleatoire_identique_a_hklib():
    import random
    from app import hklib
    rng = random.Random(2026)
    alphabet = "abcé漢\U0001F600\"\\\n\t\u2028 "
    def value(depth=0):
        kind = rng.randrange(7 if depth < 3 else 4)
        if kind == 0:
            return "".join(rng.choice(alphabet) for _ in range(rng.randrange(12)))
        if kind == 1:
            return rng.randrange(-10**20, 10**20)
        if kind == 2:
            return rng.choice([True, False, None])
        if kind == 3:
            return rng.uniform(-1e6, 1e6)
        if kind in (4, 5):
            return {"".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 6))): value(depth + 1)
                    for _ in range(rng.randrange(5))}
        return [value(depth + 1) for _ in range(rng.randrange(5))]
    for _ in range(2000):
        v = {"k": value()}
        assert ingest.canonical_event(v) == hklib.canonical_json(v)


def test_canonicalisation_refuse_nan_comme_hklib():
    with pytest.raises(ValueError):
        ingest.canonical_event({"x": float("nan")})


@pytest.mark.parametrize("n", list(range(1, 70)) + [127, 128, 129, 255, 256, 257, 500])
def test_racine_merkle_identique_a_hklib(n):
    import hashlib
    from app import hklib
    leaves = [hashlib.sha256(str(i).encode()).digest() for i in range(n)]
    assert ingest.merkle_root(leaves) == hklib.merkle_root(leaves)


# --- process_batch : fonction pure ---------------------------------------------------------

def _corpus_raw(name: str) -> bytes:
    return (_corpus() / name).read_bytes()


def _at_fixture_time():
    from datetime import datetime, timezone
    return datetime(2026, 1, 15, 10, 0, 30, tzinfo=timezone.utc)


def test_process_batch_lot_valide_meme_maillon_que_hklib():
    from app import hklib
    raw = _corpus_raw("01-normal-batch.json")
    b = json.loads(raw)
    out = ingest.process_batch(raw, 0, DEV_FP, now=_at_fixture_time())
    assert (out.code, out.cause, out.received, out.required_bits) == (0, None, len(b["logs"]), 6)
    assert out.link.merkle_root == hklib.merkle_root(hklib.merkle_leaves(b["logs"]))
    assert out.link.batch_id == b["batch_id"] and out.link.created_at == b["created_at"]


@pytest.mark.parametrize("name, code, cause", [
    ("04-invalid-signature-batch.json", 403, "signature"),
    ("07-insufficient-pow-batch.json", 429, "pow"),
    ("08-clock-skew-future.json", 422, "clock"),
])
def test_process_batch_corpus_fautif(name, code, cause):
    out = ingest.process_batch(_corpus_raw(name), 0, DEV_FP, now=_at_fixture_time())
    assert (out.code, out.cause, out.link) == (code, cause, None)


def test_process_batch_horloge_reelle_refuse_le_corpus_date():
    out = ingest.process_batch(_corpus_raw("01-normal-batch.json"), 0, DEV_FP)
    assert (out.code, out.cause) == (422, "clock")


def test_process_batch_fenetre_lot_courant_compris():
    raw = _corpus_raw("01-normal-batch.json")
    n = len(json.loads(raw)["logs"])
    assert ingest.process_batch(raw, 20_000 - n, DEV_FP, now=_at_fixture_time()).required_bits == 6
    assert ingest.process_batch(raw, 20_001 - n, DEV_FP, now=_at_fixture_time()).required_bits == 8


def test_process_batch_corps_illisible():
    out = ingest.process_batch(b"{pas du json", 0, DEV_FP)
    assert (out.code, out.cause, out.received, out.pow_checked, out.batch_id) == (422, "structure", 0, False, None)


def test_process_batch_resultat_serialisable():
    import pickle
    out = ingest.process_batch(_corpus_raw("01-normal-batch.json"), 0, DEV_FP, now=_at_fixture_time())
    assert pickle.loads(pickle.dumps(out)) == out

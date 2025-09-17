# pq_crypto.py
import oqs

import hashlib
import os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Choose Kyber variant
KEM_ALGO = "Kyber512"

def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()

def generate_kem_keypair():
    """
    Returns (public_key_bytes, private_key_bytes)
    """
    with oqs.KeyEncapsulation(KEM_ALGO) as kem:
        pk = kem.generate_keypair()
        sk = kem.export_secret_key()  # bytes
    return pk, sk

def encapsulate(public_key: bytes):
    """
    Input: recipient public key bytes
    Returns: (kem_ciphertext, shared_secret)
    """
    with oqs.KeyEncapsulation(KEM_ALGO) as kem:
        kem.set_public_key(public_key)
        ct, ss = kem.encap_secret()
    return ct, ss

def decapsulate(private_key: bytes, kem_ciphertext: bytes):
    """
    Input: recipient private key bytes and the KEM ciphertext
    Returns: shared_secret bytes
    """
    with oqs.KeyEncapsulation(KEM_ALGO) as kem:
        kem.import_secret_key(private_key)
        ss = kem.decap_secret(kem_ciphertext)
    return ss

def derive_aes_key(shared_secret: bytes) -> bytes:
    """
    Derive a 32-byte AES key from the KEM shared secret.
    """
    return sha256(shared_secret)  # 32 bytes

def aes_encrypt(aes_key: bytes, plaintext: bytes) -> dict:
    """
    AES-GCM encrypt.
    Returns dict with nonce and ciphertext.
    """
    aesgcm = AESGCM(aes_key)
    nonce = os.urandom(12)
    ct = aesgcm.encrypt(nonce, plaintext, associated_data=None)
    return {"nonce": nonce, "ciphertext": ct}

def aes_decrypt(aes_key: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    aesgcm = AESGCM(aes_key)
    pt = aesgcm.decrypt(nonce, ciphertext, associated_data=None)
    return pt

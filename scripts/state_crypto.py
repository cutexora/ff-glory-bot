# Python - state_crypto.py - AES-256-CBC state snapshot encryption.
import os
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Random import get_random_bytes
from Crypto.Util.Padding import pad, unpad

MAGIC = b"GSTATE1"
SALT_LEN = 16
IV_LEN = 16
KEY_LEN = 32
ROUNDS = 200_000


def _key(password: str, salt: bytes) -> bytes:
    return PBKDF2(password.encode("utf-8"), salt, dkLen=KEY_LEN, count=ROUNDS, hmac_hash_module=SHA256)


def encrypt_file(source: Path, target: Path, password: str):
    salt = get_random_bytes(SALT_LEN)
    iv = get_random_bytes(IV_LEN)
    cipher = AES.new(_key(password, salt), AES.MODE_CBC, iv)
    plain = source.read_bytes()
    target.write_bytes(MAGIC + salt + iv + cipher.encrypt(pad(plain, AES.block_size)))


def decrypt_file(source: Path, target: Path, password: str):
    raw = source.read_bytes()
    if not raw.startswith(MAGIC):
        raise ValueError("Invalid state file header")
    salt = raw[len(MAGIC):len(MAGIC) + SALT_LEN]
    iv = raw[len(MAGIC) + SALT_LEN:len(MAGIC) + SALT_LEN + IV_LEN]
    body = raw[len(MAGIC) + SALT_LEN + IV_LEN:]
    cipher = AES.new(_key(password, salt), AES.MODE_CBC, iv)
    target.write_bytes(unpad(cipher.decrypt(body), AES.block_size))

"""Backup encryption: AES-256-GCM in 4 MiB chunks, the key from scrypt over the backup passphrase.

File: magic b"M2L1", 16-byte salt, scrypt n/r/p (3 x u32), 8-byte nonce prefix, then chunks of
[u32 length][ciphertext+tag]. Each chunk's 12-byte nonce is the prefix + its u32 index, and the last chunk's index has
the top bit set, so a truncated file or swapped chunks fail to decrypt instead of restoring silently short.
"""
from __future__ import annotations

import io
import os
import struct
from hashlib import scrypt
from typing import BinaryIO

MAGIC = b"M2L1"
CHUNK = 4 * 1024 * 1024
N, R, P = 2 ** 15, 8, 1
LAST = 0x80000000


class BadBackup(ValueError):
    pass


def _key(passphrase: str, salt: bytes, n=N, r=R, p=P) -> bytes:
    return scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)


def encrypt(src: BinaryIO, dst: BinaryIO, passphrase: str) -> int:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, prefix = os.urandom(16), os.urandom(8)
    aes = AESGCM(_key(passphrase, salt))
    dst.write(MAGIC + salt + struct.pack(">III", N, R, P) + prefix)
    total, idx = 0, 0
    buf = src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        last = not nxt
        nonce = prefix + struct.pack(">I", idx | (LAST if last else 0))
        ct = aes.encrypt(nonce, buf, MAGIC)
        dst.write(struct.pack(">I", len(ct)) + ct)
        total += len(buf)
        idx += 1
        if last:
            return total
        buf = nxt


def decrypt(src: BinaryIO, dst: BinaryIO, passphrase: str) -> int:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    head = src.read(4 + 16 + 12 + 8)
    if len(head) < 40 or head[:4] != MAGIC:
        raise BadBackup("not a tracker backup")
    salt = head[4:20]
    n, r, p = struct.unpack(">III", head[20:32])
    prefix = head[32:40]
    aes = AESGCM(_key(passphrase, salt, n, r, p))
    total, idx, ended = 0, 0, False
    while True:
        ln = src.read(4)
        if not ln:
            break
        if ended:
            raise BadBackup("data after the last chunk")
        (size,) = struct.unpack(">I", ln)
        ct = src.read(size)
        for last in (False, True):
            try:
                pt = aes.decrypt(prefix + struct.pack(">I", idx | (LAST if last else 0)), ct, MAGIC)
                ended = last
                break
            except InvalidTag:
                pt = None
        if pt is None:
            raise BadBackup("wrong passphrase or a damaged backup")
        dst.write(pt)
        total += len(pt)
        idx += 1
    if not ended:
        raise BadBackup("the backup is cut short")
    return total


def encrypt_bytes(data: bytes, passphrase: str) -> bytes:
    out = io.BytesIO()
    encrypt(io.BytesIO(data), out, passphrase)
    return out.getvalue()


def decrypt_bytes(data: bytes, passphrase: str) -> bytes:
    out = io.BytesIO()
    decrypt(io.BytesIO(data), out, passphrase)
    return out.getvalue()

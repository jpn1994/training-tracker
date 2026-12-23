"""Web Push with the standard library only: VAPID (RFC 8292) and aes128gcm encryption (RFC 8291).

macOS's system Python has no `cryptography` package, so P-256 and AES-GCM are implemented here.
They are small and slow but only run a few times a day. They are not constant-time, which is fine
for one user sending short reminders from their own computer; don't reuse them elsewhere.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

# Only real push services: the endpoint comes from the browser, and the server must not be
# talked into sending requests anywhere else.
PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")

# ---------- P-256 ----------
P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
     0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def _add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if a[0] == b[0]:
        if (a[1] + b[1]) % P == 0:
            return None
        m = (3 * a[0] * a[0] - 3) * pow(2 * a[1], P - 2, P)
    else:
        m = (b[1] - a[1]) * pow(b[0] - a[0], P - 2, P)
    x = (m * m - a[0] - b[0]) % P
    return x, (m * (a[0] - x) - a[1]) % P


def _mul(k, pt):
    out = None
    while k:
        if k & 1:
            out = _add(out, pt)
        pt = _add(pt, pt)
        k >>= 1
    return out


def _encode(pt):
    return b"\x04" + pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big")


def _decode(raw):
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("bad public key")
    x, y = int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big")
    if x >= P or y >= P or (y * y - (x * x * x - 3 * x + B)) % P:
        raise ValueError("public key is not on the curve")
    return x, y


def new_key():
    """(private number, public key bytes)"""
    d = secrets.randbelow(N - 1) + 1
    return d, _encode(_mul(d, G))


def sign(d, msg):
    z = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    while True:
        k = secrets.randbelow(N - 1) + 1
        r = _mul(k, G)[0] % N
        s = pow(k, N - 2, N) * (z + r * d) % N
        if r and s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


# ---------- AES-128-GCM ----------
def _sbox():
    box, p, q = [0] * 256, 1, 1
    while True:
        p = p ^ (p << 1) & 0xff ^ (0x1b if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xff
        if q & 0x80:
            q ^= 0x09
        x = q ^ (q << 1 | q >> 7) ^ (q << 2 | q >> 6) ^ (q << 3 | q >> 5) ^ (q << 4 | q >> 4)
        box[p] = (x ^ 0x63) & 0xff
        if p == 1:
            break
    box[0] = 0x63
    return box


SBOX = _sbox()


def _expand(key):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= rcon
            rcon = (rcon << 1) ^ (0x11b if rcon & 0x80 else 0)
        w.append([a ^ b for a, b in zip(w[i - 4], t)])
    return [sum(w[i:i + 4], []) for i in range(0, 44, 4)]


def _block(rk, data):
    x2 = lambda b: (b << 1) ^ (0x11b if b & 0x80 else 0)
    s = [a ^ b for a, b in zip(data, rk[0])]
    for r in range(1, 11):
        s = [SBOX[s[(i + 4 * (i % 4)) % 16]] for i in range(16)]  # SubBytes + ShiftRows
        if r < 10:
            m = []
            for c in range(0, 16, 4):
                a = s[c:c + 4]
                t = a[0] ^ a[1] ^ a[2] ^ a[3]
                m += [a[i] ^ t ^ x2(a[i] ^ a[(i + 1) % 4]) for i in range(4)]
            s = m
        s = [a ^ b for a, b in zip(s, rk[r])]
    return bytes(s)


def _ghash(h, data):
    y = 0
    for i in range(0, len(data), 16):
        x, v, y = y ^ int.from_bytes(data[i:i + 16], "big"), h, 0
        for bit in range(127, -1, -1):
            if x >> bit & 1:
                y ^= v
            v = v >> 1 ^ (0xe1 << 120 if v & 1 else 0)
    return y


def aes_gcm(key, nonce, plain):
    rk = _expand(key)
    out = b""
    for i in range(0, len(plain), 16):
        stream = _block(rk, nonce + struct.pack(">I", i // 16 + 2))
        out += bytes(a ^ b for a, b in zip(plain[i:i + 16], stream))
    padded = out + bytes(-len(out) % 16) + struct.pack(">QQ", 0, len(out) * 8)
    tag = _ghash(int.from_bytes(_block(rk, bytes(16)), "big"), padded)
    tag ^= int.from_bytes(_block(rk, nonce + b"\0\0\0\1"), "big")
    return out + tag.to_bytes(16, "big")


# ---------- Web Push ----------
def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hkdf(salt, ikm, info, n):
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:n]


def encrypt(plain, p256dh, auth, key=None, salt=None):
    """RFC 8291 body for one subscription. key and salt are only passed by the tests."""
    d, pub = key or new_key()
    salt = salt or os.urandom(16)
    shared = _mul(d, _decode(p256dh))[0].to_bytes(32, "big")
    ikm = _hkdf(auth, shared, b"WebPush: info\0" + p256dh + pub, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", 4096, len(pub)) + pub + aes_gcm(cek, nonce, plain + b"\x02")


def check_subscription(sub):
    """Return a cleaned browser PushSubscription, or raise ValueError."""
    try:
        url = urlsplit(sub["endpoint"])
        keys = {k: str(sub["keys"][k]) for k in ("p256dh", "auth")}
        host = url.hostname or ""
        ok = (url.scheme == "https" and url.port in (None, 443)
              and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS))
        _decode(unb64(keys["p256dh"]))
        ok = ok and len(unb64(keys["auth"])) == 16
    except (KeyError, TypeError, AttributeError, ValueError):
        ok = False
    if not ok:
        raise ValueError("not a valid push subscription")
    return {"endpoint": sub["endpoint"], "keys": keys}


def vapid_header(endpoint, d, pub, subject):
    url = urlsplit(endpoint)
    enc = lambda o: b64(json.dumps(o, separators=(",", ":")).encode())
    head = enc({"typ": "JWT", "alg": "ES256"}) + "." + enc(
        {"aud": "https://" + url.netloc, "exp": int(time.time()) + 12 * 3600, "sub": subject})
    return "vapid t=%s.%s, k=%s" % (head, b64(sign(d, head.encode())), b64(pub))


def send(sub, message, d, pub, subject, ttl=3600, urgency="normal"):
    """POST one message. Returns (HTTP status, error text); status 0 means no connection."""
    body = encrypt(json.dumps(message).encode(), unb64(sub["keys"]["p256dh"]), unb64(sub["keys"]["auth"]))
    req = urllib.request.Request(sub["endpoint"], data=body, method="POST", headers={
        "Authorization": vapid_header(sub["endpoint"], d, pub, subject), "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": urgency})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200].decode("utf-8", "replace")
    except OSError as e:
        return 0, str(e)

"""Segurança do protocolo v3: chaves, pareamento, autenticação, criptografia e limites.

Modelo (detalhes em ../PROTOCOL.md):
  * Pareamento fora de banda: o PC gera um segredo de 256 bits e o mostra num QR code. Só quem leu o QR
    (celular) conhece o segredo.
  * Cada conexão faz desafio-resposta com HMAC-SHA256 nos dois sentidos (o celular prova que conhece o
    segredo e o PC prova a mesma coisa ao celular) e deriva chaves de sessão novas com HKDF-SHA256.
  * Todo o tráfego depois do desafio vai em registros AES-256-GCM com contador (sem repetição, sem reordenação).
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import struct
import tempfile
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTO_V3 = 3
PID_LEN = 8
PSK_LEN = 32
NONCE_LEN = 16
TAG_LEN = 16

MAGIC_V3 = b"PAB3"
MAGIC_S3 = b"PBS3"  # resposta do servidor ao pedido v3
MAGIC_E3 = b"PBE3"  # erro de versão/negociação

# tipos de registro (dentro do envelope cifrado)
T_REQUEST = 0x10
T_ACCEPT = 0x11
T_REJECT = 0x12
T_AUDIO = 0x20
T_HEARTBEAT = 0x30
T_CLOSE = 0x40
T_PAIR_GRANT = 0x50  # PC -> celular: pareamento aprovado (pid, chave, id do PC, nome)
T_PAIR_DENY = 0x51  # PC -> celular: recusado (motivo em texto)

MAGIC_PAIR = b"PAP3"  # pedido de pareamento com confirmação no PC
MAGIC_PAIR_S = b"PBP3"  # resposta do PC (chave pública efêmera)
PAIR_PUB_LEN = 65  # ponto P-256 não comprimido (0x04 | X | Y)
PAIR_TIMEOUT = 60.0  # tempo para o usuário aprovar no PC

REJECT_BUSY = 1
REJECT_NO_OUTPUT = 2
REJECT_UNSUPPORTED = 3
REJECT_INTERNAL = 4

MAX_PLAINTEXT = 16384  # tipo + dados de um registro
MAX_CIPHERTEXT = MAX_PLAINTEXT + TAG_LEN
MAX_NAME = 32
HEARTBEAT_INTERVAL = 2.0
HEARTBEAT_TIMEOUT = 6.0
SESSION_MAX_SECONDS = 12 * 3600
PAIRING_TTL = 600  # segundos que um QR não usado continua válido
MAX_DEVICES = 32


class ProtocolError(Exception):
    """Mensagem inválida, corrompida, repetida ou fora de ordem."""


# ----------------------------------------------------------------- derivação de chaves
def hkdf_sha256(ikm, salt, info, length):
    prk = hmac.new(salt if salt else b"\x00" * 32, ikm, hashlib.sha256).digest()
    okm, t, i = b"", b"", 1
    while len(okm) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        okm += t
        i += 1
    return okm[:length]


def derive_auth_key(psk):
    return hkdf_sha256(psk, b"PBv3", b"PBv3 auth", 32)


def client_proof(auth_key, pid, cnonce, snonce):
    return hmac.new(auth_key, b"PBv3 client" + pid + cnonce + snonce, hashlib.sha256).digest()


def server_proof(auth_key, pid, cnonce, snonce):
    return hmac.new(auth_key, b"PBv3 server" + pid + cnonce + snonce, hashlib.sha256).digest()


def derive_session_keys(psk, pid, cnonce, snonce):
    """Retorna (chave celular->PC, chave PC->celular)."""
    okm = hkdf_sha256(psk, cnonce + snonce, b"PBv3 session" + pid, 64)
    return okm[:32], okm[32:]


# ----------------------------------------------------------------- registros cifrados
def _nonce(counter):
    return b"\x00\x00\x00\x00" + struct.pack(">Q", counter)


class RecordWriter:
    def __init__(self, key):
        self.aes = AESGCM(key)
        self.counter = 0
        self.lock = threading.Lock()

    def seal(self, rtype, payload=b""):
        if not isinstance(rtype, int) or not 0 <= rtype <= 0xFF:
            raise ProtocolError("tipo de registro inválido")
        plain = bytes([rtype]) + payload
        if len(plain) > MAX_PLAINTEXT:
            raise ProtocolError("registro grande demais")
        with self.lock:
            if self.counter >= 1 << 64:
                raise ProtocolError("limite de registros da sessão atingido")
            header = struct.pack(">H", len(plain) + TAG_LEN)
            ct = self.aes.encrypt(_nonce(self.counter), plain, header)
            self.counter += 1
        return header + ct


class RecordReader:
    def __init__(self, key):
        self.aes = AESGCM(key)
        self.counter = 0

    def open(self, header, ciphertext):
        if len(header) != 2 or len(ciphertext) < TAG_LEN + 1 or len(ciphertext) > MAX_CIPHERTEXT:
            raise ProtocolError("tamanho de registro inválido")
        if struct.unpack(">H", header)[0] != len(ciphertext):
            raise ProtocolError("cabeçalho de registro inconsistente")
        if self.counter >= 1 << 64:
            raise ProtocolError("limite de registros da sessão atingido")
        try:
            plain = self.aes.decrypt(_nonce(self.counter), ciphertext, header)
        except InvalidTag:
            raise ProtocolError("registro inválido (adulterado, repetido ou fora de ordem)")
        self.counter += 1
        if not plain:
            raise ProtocolError("registro vazio")
        return plain[0], plain[1:]


def read_record(conn, reader, recv_exact):
    header = recv_exact(conn, 2)
    (n,) = struct.unpack(">H", header)
    if n < TAG_LEN + 1 or n > MAX_CIPHERTEXT:
        raise ProtocolError(f"tamanho de registro inválido: {n}")
    return reader.open(header, recv_exact(conn, n))


# ----------------------------------------------------------------- origem da conexão
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def is_local_address(ip):
    """Só aceitamos conexões de redes locais (privadas, link-local, loopback e CGNAT/Tailscale)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private or a.is_loopback or a.is_link_local or (a.version == 4 and a in _CGNAT)


# ----------------------------------------------------------------- limite de tentativas
class AuthLimiter:
    """Bloqueia tentativas inválidas sem permitir crescimento ilimitado de memória."""

    def __init__(
        self, max_fails=5, window=60.0, base_block=60.0, max_block=900.0,
        clock=time.time, max_entries=4096,
    ):
        self.max_fails, self.window = max_fails, window
        self.base_block, self.max_block = base_block, max_block
        self.clock = clock
        self.max_entries = max(1, int(max_entries))
        self.lock = threading.Lock()
        self.fails = {}  # ip -> [timestamps]
        self.blocked_until = {}
        self.strikes = {}
        self.last_seen = {}
        self._operations = 0

    def _remember_locked(self, ip, now):
        if ip not in self.last_seen and len(self.last_seen) >= self.max_entries:
            oldest = min(self.last_seen, key=self.last_seen.get)
            self.last_seen.pop(oldest, None)
            self.fails.pop(oldest, None)
            self.blocked_until.pop(oldest, None)
            self.strikes.pop(oldest, None)
        self.last_seen[ip] = now
        self._operations += 1
        if self._operations % 64 == 0:
            self._prune_locked(now)

    def _prune_locked(self, now):
        retention = max(self.window * 10, self.max_block * 2)
        for ip, seen in list(self.last_seen.items()):
            if now - seen <= retention or self.blocked_until.get(ip, 0) > now:
                continue
            self.last_seen.pop(ip, None)
            self.fails.pop(ip, None)
            self.blocked_until.pop(ip, None)
            self.strikes.pop(ip, None)
        for ip, until in list(self.blocked_until.items()):
            if until <= now and ip not in self.last_seen:
                self.blocked_until.pop(ip, None)

    def blocked(self, ip):
        with self.lock:
            now = self.clock()
            self._remember_locked(ip, now)
            until = self.blocked_until.get(ip, 0)
            return max(0.0, until - now)

    def record_fail(self, ip):
        with self.lock:
            now = self.clock()
            self._remember_locked(ip, now)
            lst = [t for t in self.fails.get(ip, []) if now - t < self.window]
            lst.append(now)
            self.fails[ip] = lst
            if len(lst) >= self.max_fails:
                n = self.strikes.get(ip, 0)
                self.strikes[ip] = n + 1
                self.blocked_until[ip] = now + min(self.base_block * (2 ** n), self.max_block)
                self.fails[ip] = []
                return True
            return False

    def record_success(self, ip):
        with self.lock:
            now = self.clock()
            self._remember_locked(ip, now)
            self.fails.pop(ip, None)
            self.strikes.pop(ip, None)
            self.blocked_until.pop(ip, None)


# ----------------------------------------------------------------- dispositivos autorizados
class DeviceRegistry:
    """Lista de celulares pareados (segredos incluídos), salva em JSON com permissão restrita."""

    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.RLock()
        self.dummy = secrets.token_bytes(32)  # para não revelar, pelo tempo, se um id existe
        self.data = {"pcid": secrets.token_hex(PID_LEN), "devices": []}
        self._load()

    # -- arquivo
    @staticmethod
    def _valid_hex(value, length):
        return (
            isinstance(value, str)
            and len(value) == length * 2
            and all(ch in "0123456789abcdefABCDEF" for ch in value)
        )

    def _quarantine_corrupt_file(self):
        if not os.path.exists(self.path):
            return
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        backup = f"{self.path}.corrupt-{stamp}"
        suffix = 1
        while os.path.exists(backup):
            backup = f"{self.path}.corrupt-{stamp}-{suffix}"
            suffix += 1
        try:
            os.replace(self.path, backup)
        except OSError:
            # Não sobrescreve nem apaga o arquivo original quando não pode isolá-lo.
            pass

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except FileNotFoundError:
            return
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._quarantine_corrupt_file()
            return
        if not isinstance(d, dict):
            self._quarantine_corrupt_file()
            return

        pcid = d.get("pcid")
        if self._valid_hex(pcid, PID_LEN):
            self.data["pcid"] = pcid.lower()

        raw_devices = d.get("devices", [])
        if not isinstance(raw_devices, list):
            raw_devices = []

        devices = []
        seen = set()
        for item in raw_devices:
            if not isinstance(item, dict):
                continue
            pid = item.get("pid")
            secret_text = item.get("secret")
            if not self._valid_hex(pid, PID_LEN) or pid.lower() in seen:
                continue
            if not isinstance(secret_text, str):
                continue
            try:
                secret = base64.b64decode(secret_text, validate=True)
            except (ValueError, TypeError):
                continue
            if len(secret) != PSK_LEN:
                continue
            try:
                created = float(item.get("created", self.clock()))
                last_seen = float(item.get("last_seen", 0))
                expires = float(item.get("expires", 0))
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(map(lambda n: n == n and abs(n) != float("inf"), (created, last_seen, expires))):
                continue
            devices.append({
                "pid": pid.lower(),
                "secret": base64.b64encode(secret).decode("ascii"),
                "name": str(item.get("name", ""))[:MAX_NAME],
                "created": created,
                "last_seen": last_seen,
                "last_ip": str(item.get("last_ip", ""))[:64],
                "active": bool(item.get("active", False)),
                "expires": expires,
            })
            seen.add(pid.lower())
        self.data["devices"] = devices

    def _save(self):
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".devices-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(self.data, f, ensure_ascii=False, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            if os.name != "nt":
                try:
                    dir_fd = os.open(directory, os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    # -- operações
    @property
    def pcid(self):
        return self.data["pcid"]

    def _purge(self):
        now = self.clock()
        before = len(self.data["devices"])
        self.data["devices"] = [d for d in self.data["devices"]
                                if d.get("active") or d.get("expires", 0) > now]
        return before != len(self.data["devices"])

    def create_pairing(self):
        """Cria um pareamento novo (ainda pendente). Retorna (pid_hex, segredo_bytes)."""
        with self.lock:
            self._purge()
            if len(self.data["devices"]) >= MAX_DEVICES:
                raise ValueError("limite de dispositivos pareados atingido; remova algum")
            pid = secrets.token_hex(PID_LEN)
            psk = secrets.token_bytes(PSK_LEN)
            self.data["devices"].append({
                "pid": pid, "secret": base64.b64encode(psk).decode(), "name": "", "created": self.clock(),
                "last_seen": 0, "last_ip": "", "active": False, "expires": self.clock() + PAIRING_TTL,
            })
            self._save()
            return pid, psk

    def get_secret(self, pid_hex):
        with self.lock:
            for d in self.data["devices"]:
                if d["pid"] == pid_hex:
                    if not d.get("active") and d.get("expires", 0) <= self.clock():
                        return None
                    return base64.b64decode(d["secret"])
            return None

    def mark_seen(self, pid_hex, ip, name):
        with self.lock:
            for d in self.data["devices"]:
                if d["pid"] == pid_hex:
                    d["active"], d["expires"] = True, 0
                    d["last_seen"], d["last_ip"] = self.clock(), ip
                    if name:
                        d["name"] = name[:MAX_NAME]
            self._save()

    def revoke(self, pid_hex):
        with self.lock:
            n = len(self.data["devices"])
            self.data["devices"] = [d for d in self.data["devices"] if d["pid"] != pid_hex]
            self._save()
            return len(self.data["devices"]) != n

    def list_devices(self):
        with self.lock:
            if self._purge():
                self._save()
            return [{k: d[k] for k in ("pid", "name", "created", "last_seen", "last_ip", "active")}
                    for d in self.data["devices"]]

    def dummy_secret(self, pid):
        return hmac.new(self.dummy, pid, hashlib.sha256).digest()


# ----------------------------------------------------------------- link de pareamento (QR)
def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64u_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def pairing_link(host, port, pcid, pid, psk, name):
    from urllib.parse import quote

    return f"phonebridge://{host}:{port}?v=3&id={pcid}&pid={pid}&k={b64u(psk)}&n={quote(name)}"


# ----------------------------------------------------------------- pareamento com confirmação no PC
# Sem QR code não existe segredo prévio, então usamos ECDH (P-256) efêmero e um CÓDIGO DE 6 DÍGITOS que os dois
# aparelhos mostram: o usuário compara os códigos e aprova no PC. Quem tentar se colocar no meio da conversa
# (MITM) acaba com chaves diferentes de cada lado e, portanto, com códigos diferentes: o usuário recusa.
def pair_generate():
    """Retorna (chave privada, chave pública de 65 bytes)."""
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return priv, pub


def pair_derive(priv, peer_pub, cpub, spub):
    """Retorna (chave celular->PC, chave PC->celular, código de 6 dígitos). Levanta ProtocolError se a chave for inválida."""
    try:
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer_pub)
        shared = priv.exchange(ec.ECDH(), peer)
    except (ValueError, TypeError):
        raise ProtocolError("chave pública de pareamento inválida")
    salt = cpub + spub
    okm = hkdf_sha256(shared, salt, b"PBv3 pair", 64)
    sas = int.from_bytes(hkdf_sha256(shared, salt, b"PBv3 sas", 4), "big") % 1_000_000
    return okm[:32], okm[32:], f"{sas:06d}"


class PairRateLimiter:
    """No máximo `per_ip` pedidos de pareamento por origem e `total` no geral dentro da janela (evita encher o PC de janelas)."""

    def __init__(self, per_ip=3, total=10, window=60.0, clock=time.time):
        self.per_ip, self.total, self.window, self.clock = per_ip, total, window, clock
        self.lock = threading.Lock()
        self.hits = []  # (ip, t)

    def allow(self, ip):
        with self.lock:
            now = self.clock()
            self.hits = [(i, t) for (i, t) in self.hits if now - t < self.window]
            if len(self.hits) >= self.total or sum(1 for i, _ in self.hits if i == ip) >= self.per_ip:
                return False
            self.hits.append((ip, now))
            return True

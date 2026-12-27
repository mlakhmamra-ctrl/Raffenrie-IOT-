"""Mots de passe, sessions signées et limitation des tentatives de connexion."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque

_N, _R, _P = 2**14, 8, 1
PREFIXE = "scrypt$"


def hacher_mot_de_passe(mot_de_passe: str) -> str:
    sel = secrets.token_bytes(16)
    cle = hashlib.scrypt(mot_de_passe.encode(), salt=sel, n=_N, r=_R, p=_P)
    return f"{PREFIXE}{sel.hex()}${cle.hex()}"


def est_hache(valeur: str) -> bool:
    return valeur.startswith(PREFIXE)


def verifier_mot_de_passe(mot_de_passe: str, stocke: str) -> bool:
    try:
        _, sel, cle = stocke.split("$")
        calcule = hashlib.scrypt(
            mot_de_passe.encode(), salt=bytes.fromhex(sel), n=_N, r=_R, p=_P
        )
        return hmac.compare_digest(calcule, bytes.fromhex(cle))
    except ValueError:
        return False


# Comparé quand l'utilisateur n'existe pas, pour que le temps de réponse
# ne révèle pas quels comptes existent.
HACHE_FACTICE = hacher_mot_de_passe(secrets.token_hex(16))


def _signature(corps: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), corps, hashlib.sha256).hexdigest()


def empreinte(hache: str) -> str:
    """Change avec le mot de passe : les sessions ouvertes avant deviennent invalides."""
    return hashlib.sha256(hache.encode()).hexdigest()[:16]


def creer_session(username: str, version: str, secret: str, duree: int) -> str:
    contenu = {"u": username, "v": version, "exp": int(time.time()) + duree}
    corps = base64.urlsafe_b64encode(json.dumps(contenu).encode())
    return f"{corps.decode()}.{_signature(corps, secret)}"


def lire_session(jeton: str, secret: str):
    """Retourne {username, version}, ou None si le jeton est invalide ou expiré."""
    try:
        corps, signature = jeton.encode().rsplit(b".", 1)
        if not hmac.compare_digest(signature, _signature(corps, secret).encode()):
            return None
        contenu = json.loads(base64.urlsafe_b64decode(corps))
        if contenu["exp"] < time.time():
            return None
        return {"username": contenu["u"], "version": contenu["v"]}
    except (ValueError, KeyError):
        return None


class LimiteurTentatives:
    """Bloque une clé après `maximum` échecs dans une fenêtre glissante."""

    def __init__(self, maximum: int = 5, fenetre: int = 300):
        self.maximum, self.fenetre = maximum, fenetre
        self._echecs = defaultdict(deque)

    def est_bloque(self, cle) -> bool:
        limite = time.monotonic() - self.fenetre
        for k in list(self._echecs):
            while self._echecs[k] and self._echecs[k][0] < limite:
                self._echecs[k].popleft()
            if not self._echecs[k]:
                del self._echecs[k]
        return len(self._echecs.get(cle, ())) >= self.maximum

    def echec(self, cle):
        self._echecs[cle].append(time.monotonic())

    def succes(self, cle):
        self._echecs.pop(cle, None)

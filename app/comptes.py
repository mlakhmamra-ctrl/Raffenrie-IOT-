"""Dépannage : redonne accès à un administrateur qui a perdu son mot de passe.

docker compose exec webapp python comptes.py <utilisateur>
"""
import sys
from getpass import getpass

import db
from security import hacher_mot_de_passe

if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    mot_de_passe = getpass("Nouveau mot de passe (10 caractères minimum) : ")
    if len(mot_de_passe) < 10:
        sys.exit("Trop court.")
    with db.curseur() as cur:
        cur.execute(
            "INSERT INTO users (username, password, role) VALUES (%s, %s, 'admin') "
            "ON CONFLICT (username) DO UPDATE SET password = EXCLUDED.password, role = 'admin'",
            (sys.argv[1], hacher_mot_de_passe(mot_de_passe)),
        )
        cur.execute(
            "INSERT INTO journal (utilisateur, action) VALUES ('serveur', %s)",
            (f"Accès administrateur de {sys.argv[1]} rétabli en ligne de commande",),
        )
    print("Compte mis à jour.")

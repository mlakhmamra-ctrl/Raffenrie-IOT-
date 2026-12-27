# Installer la plateforme sur un site

Pour la personne qui installe et administre le serveur, avec le responsable maintenance du site.

## Avant de commencer

**Ce que la plateforme fait dès le premier jour** : mesures en direct, historique, alarmes par
seuils, e-mails, acquittement, maintenance.

**Ce qu'elle ne fait pas encore** : prédire les pannes. Le modèle livré a appris sur une simulation ;
il est désactivé avec de vrais capteurs. Il faut d'abord plusieurs mois d'historique du site, avec les
dates et les causes des pannes réelles.

**Ce qu'elle ne remplace pas** : les automates de sécurité, l'arrêt d'urgence, les rondes. Elle n'est
pas certifiée (IEC 61511, IEC 62443, ATEX). Elle lit les automates et n'y écrit jamais.

Elle n'a pas encore fonctionné sur un vrai site : commencer par un **pilote** (voir la fin).

À réunir :

- un serveur Linux dédié : 4 cœurs, 16 Go de mémoire, disque SSD de 200 Go, onduleur ;
- Docker avec Compose 2.24 ou plus, démarré automatiquement avec le serveur ;
- une adresse fixe, ou un nom sur le réseau de l'usine ;
- **l'heure synchronisée (NTP)** sur le serveur et les capteurs : une mesure mal datée est perdue pour
  les courbes et les alarmes ;
- un compte sur le serveur d'e-mail de l'entreprise ;
- pour chaque machine, les seuils du constructeur ;
- l'accord du responsable informatique industrielle pour le branchement réseau.

## 1. Configurer

```bash
git clone https://github.com/mlakhmamra-ctrl/Raffenrie-IOT-.git raffinerie && cd raffinerie
cp .env.example .env && chmod 600 .env
```

Dans `.env`, remplacer chaque `replace-with-...` par une valeur différente, puis :

```ini
COMPOSE_FILE=docker-compose.yml:docker-compose.usine.yml
SIMULATION=0
SITE_ADRESSE=supervision.usine.local
MQTT_CAPTEURS_PASSWORD=...

SMTP_SERVER=smtp.entreprise.fr
SMTP_PORT=587
SMTP_SECURITE=starttls
SMTP_USER=...
SMTP_PASSWORD=...
SMTP_FROM=supervision@entreprise.fr
ALERT_EMAIL_RECIPIENT=maintenance@entreprise.fr,astreinte@entreprise.fr

SAUVEGARDE_DOSSIER=/mnt/sauvegardes
```

`SAUVEGARDE_DOSSIER` doit être sur **un autre disque ou un partage réseau** : une copie sur le même
disque disparaît avec lui.

## 2. Démarrer

```bash
docker compose up -d --build
docker compose ps
```

Pare-feu : ouvrir seulement 443 et 80 (interface) aux postes des opérateurs, et 8883 (MQTT) aux
capteurs. Tout le reste n'est accessible que depuis le serveur.

Récupérer le certificat de l'autorité créée par l'installation, et l'installer sur les postes et les
capteurs :

```bash
docker compose cp https:/certs/ca.crt .
```

Pour utiliser les certificats de l'entreprise, remplacer `ca.crt`, `serveur.crt` et `serveur.key` dans
le volume `certs`, supprimer `ca.key`, puis `docker compose up -d --force-recreate mqtt https`.
Le certificat automatique dure 800 jours ; un `docker compose up -d --force-recreate certificats mqtt
https` dans son dernier mois le renouvelle.

## 3. Brancher les mesures

### Automates (OPC UA)

1. Demander à l'automaticien un compte OPC UA **en lecture seule**.
2. Copier `volumes/usine/opcua.exemple.csv` en `volumes/usine/opcua.csv`, avec une ligne par capteur.
   La valeur enregistrée est `valeur lue × facteur + decalage`, dans l'unité attendue.
3. Renseigner `OPCUA_URL` (`opc.tcp://adresse:4840`), `OPCUA_USER`, `OPCUA_PASSWORD` et, si le serveur
   l'exige, `OPCUA_SECURITE`.
4. `docker compose --profile opcua up -d`, puis `docker compose logs -f passerelle`.

Une valeur que l'automate signale comme douteuse n'est pas enregistrée.

### Capteurs MQTT

Publier sur `sensors/<machine>/<capteur>`, port 8883 avec TLS, compte `capteurs` :

```json
{"machine_id": "P-101", "type_capteur": "pression", "valeur": 12.6, "timestamp": "2026-01-31T08:00:00Z"}
```

| Capteur | Unité |
|---|---|
| `temperature` | °C |
| `pression` | bar |
| `vibration` | mm/s efficaces |
| `debit` | m³/h |

Heure en UTC. Une mesure toutes les 2 à 5 secondes par capteur.

Autre protocole (Modbus, 4-20 mA) : passer par l'automate ou une passerelle du commerce vers OPC UA
ou MQTT.

## 4. Régler dans l'interface

Ouvrir `https://<SITE_ADRESSE>` avec le compte administrateur.

1. **Machines** : déclarer chaque machine avec ses capteurs. Supprimer `P-101`, créée pour l'exemple,
   si elle n'existe pas sur le site.
2. **Seuils** : saisir les seuils généraux, puis ceux de chaque machine différente, depuis sa page.
   Le débit et la pression dépendent beaucoup de la pompe : **ne pas garder les valeurs par défaut**.
3. **Comptes** : un compte par personne. `Opérateur` consulte et acquitte, `Administrateur` règle.
4. Passer les machines à l'arrêt **en maintenance** : sinon, pression et débit nuls déclenchent une
   alarme critique.

## 5. Vérifier avant de s'y fier

- [ ] Chaque valeur affichée est égale à celle de l'afficheur local ou de l'automate.
- [ ] Un seuil abaissé volontairement déclenche l'alarme **et l'e-mail**. Le remettre ensuite.
- [ ] Un capteur débranché 7 minutes déclenche un e-mail.
- [ ] Le serveur redémarré reprend seul.
- [ ] Une sauvegarde a été restaurée (ci-dessous).

## Sauvegarder et restaurer

La copie est quotidienne ; sa date est affichée dans la page Services. Pour en faire une tout de suite :

```bash
docker compose exec sauvegarde sh /scripts/sauvegarder.sh une-fois
```

La restauration crée une **nouvelle** base et ne touche pas à celle en service :

```bash
docker compose exec sauvegarde sh /scripts/restaurer.sh iotdb-20260131T080000Z.dump iotdb_restauree
```

Pour l'utiliser : `DB_NAME=iotdb_restauree` dans `.env`, puis `docker compose up -d`.
Garder aussi une copie de `.env` en lieu sûr : il n'est pas dans la sauvegarde.

## Entretenir

| Besoin | Commande |
|---|---|
| Mettre à jour (sauvegarder avant) | `git pull && docker compose up -d --build` |
| Voir les erreurs | `docker compose logs --since 1h` |
| Mot de passe administrateur perdu | `docker compose exec webapp python comptes.py <utilisateur>` |
| Ouvrir Grafana depuis un poste | `ssh -L 3000:localhost:3000 serveur`, puis `http://localhost:3000` |

Limites à connaître : un seul serveur, donc pas de surveillance pendant son arrêt ; e-mail seulement,
pas de SMS ; une alarme qui dure plus de 24 heures doit être acquittée de nouveau.

## Déroulement conseillé du pilote

1. **2 semaines, 1 à 3 pompes, en observation.** Les alarmes ne vont qu'à la personne chargée du
   pilote. Comparer avec l'existant, corriger les seuils.
2. **2 à 3 mois.** Les alarmes vont à l'équipe, en complément des moyens actuels. Noter chaque panne :
   machine, date, cause.
3. **Bilan** : alarmes utiles, fausses alarmes, pannes manquées. Étendre, corriger ou arrêter.
4. **Prédiction** : avec cet historique, entraîner un modèle propre au site et le comparer aux seuils
   avant de l'activer. Ce travail reste à faire.

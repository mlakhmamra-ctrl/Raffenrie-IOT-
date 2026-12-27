#!/bin/sh
# Crée l'autorité locale et le certificat du serveur (HTTPS et MQTT).
# Pour utiliser ceux de l'entreprise : déposer ca.crt, serveur.crt et serveur.key dans le volume.
set -eu
cd /certs
[ -n "$SITE_ADRESSE" ]
if [ -f serveur.crt ] && openssl x509 -checkend 2592000 -noout -in serveur.crt >/dev/null; then
    echo "Certificat valable plus de 30 jours : conservé"
    exit 0
fi
if [ ! -f ca.key ] && [ -f ca.crt ]; then
    echo "Le certificat de l'entreprise expire dans moins de 30 jours : à remplacer"
    exit 0
fi
umask 077
if [ ! -f ca.key ]; then
    openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -keyout ca.key -out ca.crt \
        -subj "/CN=Raffinerie IoT, autorité locale" -utf8 \
        -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
fi
case "$SITE_ADRESSE" in
    *[!0-9.]*) nom="DNS:$SITE_ADRESSE" ;;
    *) nom="IP:$SITE_ADRESSE" ;;
esac
cat >ext.cnf <<EOF
subjectAltName=$nom
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
EOF
openssl req -newkey rsa:2048 -nodes -keyout serveur.key -out serveur.csr -subj "/CN=$SITE_ADRESSE"
openssl x509 -req -in serveur.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 800 \
    -extfile ext.cnf -out serveur.crt
rm -f serveur.csr ext.cnf
chmod 644 ca.crt serveur.crt
echo "Certificat créé pour $SITE_ADRESSE"

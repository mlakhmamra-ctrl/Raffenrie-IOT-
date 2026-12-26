# Image commune au master, au worker et aux jobs : mêmes versions partout.
FROM apache/spark:3.4.1
USER root
COPY spark/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
# Connecteurs figés dans l'image : aucun téléchargement au démarrage.
RUN set -e; cd /opt/spark/jars; m=https://repo1.maven.org/maven2; \
    for j in \
      org/apache/spark/spark-sql-kafka-0-10_2.12/3.4.1/spark-sql-kafka-0-10_2.12-3.4.1.jar \
      org/apache/spark/spark-token-provider-kafka-0-10_2.12/3.4.1/spark-token-provider-kafka-0-10_2.12-3.4.1.jar \
      org/apache/kafka/kafka-clients/3.3.2/kafka-clients-3.3.2.jar \
      org/apache/commons/commons-pool2/2.11.1/commons-pool2-2.11.1.jar \
      org/postgresql/postgresql/42.6.0/postgresql-42.6.0.jar; \
    do python3 -c "import sys, urllib.request as u; u.urlretrieve(sys.argv[1], sys.argv[2])" "$m/$j" "$(basename $j)"; done
COPY spark/metrics.properties spark/spark-defaults.conf /opt/spark/conf/
WORKDIR /app
COPY common/physique.py spark/*.py ./
ENV PYTHONUNBUFFERED=1

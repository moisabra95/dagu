ARG DAGU_IMAGE=dagu-fork:local
FROM ${DAGU_IMAGE}
USER root
RUN apt-get update -o Acquire::Retries=3 \
 && apt-get install -y --no-install-recommends fuse python3-llfuse python3-psycopg2 \
 && rm -rf /var/lib/apt/lists/*
COPY pgfs.py sample_rows.py schema.sql start.sh import_home.py check_storage.py /opt/dagu-postgres/
ENTRYPOINT ["/usr/local/bin/tini", "--", "/bin/bash", "/opt/dagu-postgres/start.sh"]
CMD ["dagu", "start-all"]

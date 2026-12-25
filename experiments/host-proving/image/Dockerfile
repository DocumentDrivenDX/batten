FROM python:3.11-slim-bookworm
ARG ENVIRONMENT_SHA256
ARG UMF_RUNTIME_URL
RUN apt-get update \
 && apt-get install -y --no-install-recommends util-linux ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
COPY app /srv/app
COPY operator /srv/operator
WORKDIR /srv/app
RUN python -m venv /opt/app \
 && /opt/app/bin/pip install --require-hashes -r requirements.txt
RUN mkdir /tmp/runtime \
 && curl -fsSL -o "/tmp/runtime/${UMF_RUNTIME_URL##*/}" "$UMF_RUNTIME_URL" \
 && python -m venv /opt/operator \
 && /opt/operator/bin/pip install --find-links /tmp/runtime -r /srv/operator/operator-requirements.txt \
 && rm -rf /tmp/runtime
COPY shim.py probe.py provision.py rls_sql.py lockless.py /opt/shim/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN useradd --system --uid 10001 --home-dir /nonexistent batten \
 && mkdir -p /tmp/batten-audit && chown batten /tmp/batten-audit
USER batten
ENV BATTEN_IDENTITY_VERIFICATION=headers \
    BATTEN_AUDIT_DIRECTORY=/tmp/batten-audit \
    BATTEN_POSTGRES_RESOURCE=postgres:example/host-proving \
    DATABRICKS_HOST=desk.example.cloud.databricks.com \
    BATTEN_ENVIRONMENT_SHA256=${ENVIRONMENT_SHA256}
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["serve"]

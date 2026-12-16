FROM python:3.12-slim
RUN useradd -u 10001 -m app
WORKDIR /srv
# Company TLS-inspection root CA(s): put *.crt files in deploy/ca/ (a public certificate, never a key).
# Without this, pip and Hugging Face downloads fail behind a proxy with "CERTIFICATE_VERIFY_FAILED".
COPY deploy/ca/ /usr/local/share/ca-certificates/
RUN update-ca-certificates
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
COPY requirements.txt .
# CPU-only torch keeps the image about 2 GB smaller than the default CUDA build
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir -r requirements.txt
COPY --chown=10001:10001 app app
COPY --chown=10001:10001 ui ui
COPY --chown=10001:10001 .streamlit .streamlit
COPY --chown=10001:10001 data/policies data/policies
COPY --chown=10001:10001 data/knowledge data/knowledge
COPY --chown=10001:10001 models models
COPY --chown=10001:10001 data/demo data/demo
COPY --chown=10001:10001 scripts scripts
COPY --chown=10001:10001 policies policies
# /data holds the database, logs and memory file. Docker copies this ownership into a new named volume,
# so the non-root user can write to it even though the rest of the container is read-only.
RUN mkdir -p /data/logs && chown -R 10001:10001 /data
USER 10001
# The API image answers /healthz; compose overrides this for the UI service.
HEALTHCHECK --interval=15s --timeout=3s --retries=5 CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/healthz')" || exit 1

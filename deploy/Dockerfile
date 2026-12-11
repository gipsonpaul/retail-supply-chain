FROM python:3.12-slim
RUN useradd -u 10001 -m app
WORKDIR /srv
COPY requirements.txt .
# CPU-only torch keeps the image about 2 GB smaller than the default CUDA build
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir -r requirements.txt
COPY app app
COPY ui ui
COPY data/policies data/policies
COPY data/knowledge data/knowledge
COPY models models
COPY data/demo data/demo
COPY scripts scripts
COPY policies policies
USER 10001

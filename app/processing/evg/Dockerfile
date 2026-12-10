# EVG worker image (processing zone, GPU). Code only; the ~25 GB models are mounted at /models (see evg.yml / README).
# torch in requirements_freeze.txt ships CUDA 13 wheels: the GPU host needs an NVIDIA driver for CUDA 13 and the NVIDIA
# container toolkit. Build where pip can reach PyPI (the build host, not the running processing network).
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/models/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    EVG_ROOT=/opt/evg EVG_SKIP_DISK_GUARD=1
RUN apt-get update && apt-get install -y --no-install-recommends tini libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements_freeze.txt /tmp/req.txt
RUN pip install -r /tmp/req.txt psycopg2-binary==2.9.10 pytest
COPY . /opt/evg
# rewrite the original machine's absolute paths to /opt/evg (package-level relocate.py; see RUNBOOK section 3)
RUN cd /opt/evg && python relocate.py --apply && chmod +x docker-entrypoint.sh evg_worker/*.sh \
    && useradd -u 1001 -m evg && mkdir -p /opt/evg/evg_worker/state && chown -R evg /opt/evg/evg_worker/state
USER evg
WORKDIR /opt/evg/evg_worker
ENTRYPOINT ["tini", "--", "/opt/evg/docker-entrypoint.sh"]
CMD ["python", "-u", "tick.py", "--live", "--lanes", "gdelt,trusted,satp", "--cap", "gdelt=42,trusted=100", "--gemma-conc", "8", "--stories-every-h", "6"]

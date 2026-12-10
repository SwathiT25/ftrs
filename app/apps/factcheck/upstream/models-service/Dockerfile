FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HUB_OFFLINE=1 EDUI_MODELS_DIR=/models
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu \
      torch==2.12.0+cpu transformers==5.10.2 sentence-transformers==6.3.0 numpy==2.4.2 safetensors==0.7.0 tokenizers==0.22.2
WORKDIR /app
COPY service.py prop_encoder.py fetch_models.py models.lock ./
# weights are not in the image: the models folder is mounted read-only at /models (see models.lock and fetch_models.py)
ENV HF_HOME=/models/hf
RUN groupadd -g 1002 app && useradd -u 1001 -g 1002 -m app
USER app
EXPOSE 8771
CMD ["python", "service.py"]

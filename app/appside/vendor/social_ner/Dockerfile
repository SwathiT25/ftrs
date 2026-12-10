FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 HF_HOME=/models
COPY requirements.txt .
# CPU-only torch keeps the image small; drop the extra index for a GPU image
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu torch \
 && pip install --no-cache-dir -r requirements.txt
# bake the model into the image so the container starts offline
RUN python -c "from transformers import pipeline; pipeline('ner', model='paniyoor/ModernBERT_NER_SocialMedia_v6')"
COPY ner_pipeline ner_pipeline
CMD ["python", "-m", "ner_pipeline", "run"]

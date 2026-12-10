# Social Topic & Theme Labelling worker (processing zone).
# Calls hosted Gemma (gemma-4-26b-a4b-it) via OpenAI-compatible HTTP API and writes
# `topic` & `subtopic` columns on landing_social platform tables as role `preproc`.
FROM python:3.12-slim

RUN useradd -u 10002 -m socialtopics
WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

USER 10002
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "scripts/43p_prod_label.py"]
CMD ["--confirm-run"]

# Local model microservices for Social Media processing:
#   - fastText LID (lid_server.py, :8791)
#   - cardiffnlp/twitter-xlm-roberta-base-sentiment (sentiment_server.py, :8792)
FROM python:3.12-slim

RUN useradd -u 10002 -m socialmodels
WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Fetch checksum-pinned fastText lid.176.bin at build time (no internet at runtime)
RUN mkdir -p /app/models \
 && python -c "import urllib.request; urllib.request.urlretrieve('https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.bin', '/app/models/lid.176.bin')" \
 && echo "7e69ec5451bc261cc7844e49e4792a85d7f09c06789ec800fc4a44aec362764e  /app/models/lid.176.bin" | sha256sum -c -

COPY lid_server.py sentiment_server.py /app/
RUN chown -R 10002:10002 /app

USER 10002
ENV PYTHONUNBUFFERED=1 LID_MODEL_PATH=/app/models/lid.176.bin SENTIMENT_DEVICE=cpu
EXPOSE 8791 8792
CMD ["uvicorn", "sentiment_server:app", "--host", "0.0.0.0", "--port", "8792"]

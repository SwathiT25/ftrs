# App-side workers (air-gapped zone). No internet at runtime; talks only to the app databases, the app OpenSearch and
# the embedding service. Everything that would be fetched at first use is fetched here, at build time.
FROM python:3.12-slim
ENV TIKTOKEN_CACHE_DIR=/opt/appside/tiktoken
RUN pip install --no-cache-dir psycopg2-binary==2.9.10 "psycopg[binary]==3.3.9" tiktoken==0.14.0 requests==2.34.2 python-dotenv==1.2.4 \
 && python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
 && useradd -u 10002 -m appside && mkdir /state && chown 10002 /state
# social translation (enrich.social_translate): its own venv with the server venv's exact versions (02/12), and the
# fastText model fetched HERE, at build, checksum-pinned to the server's copy (never at run time: no internet)
RUN python -m venv /opt/venv-translate  && /opt/venv-translate/bin/pip install --no-cache-dir fasttext-wheel==0.9.2 langdetect==1.0.9 numpy==2.5.4         psycopg2-binary==2.9.13 python-dotenv==1.2.4 requests==2.34.2  && mkdir -p /opt/appside/models  && python -c "import urllib.request; urllib.request.urlretrieve('https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.bin', '/opt/appside/models/lid.176.bin')"  && echo "7e69ec5451bc261cc7844e49e4792a85d7f09c06789ec800fc4a44aec362764e  /opt/appside/models/lid.176.bin" | sha256sum -c -
# social embedding + FAISS (enrich.social_embed): its own venv with the server pipeline's .venv versions (02/12)
RUN python -m venv /opt/venv-embed && /opt/venv-embed/bin/pip install --no-cache-dir faiss-cpu==1.15.0 numpy==2.5.2 psycopg2-binary==2.9.12 requests==2.34.2 python-dotenv==1.2.2 && mkdir -p /state/social && chown -R 10002 /state
WORKDIR /opt/appside
COPY fortress_sanitize fortress_sanitize
COPY importer importer
COPY indexer indexer
COPY enrich enrich
COPY vendor vendor
COPY sql sql
USER 10002
ENV PYTHONUNBUFFERED=1 TRANSLATE_PYTHON=/opt/venv-translate/bin/python EMBED_PYTHON=/opt/venv-embed/bin/python
ENTRYPOINT ["python", "-m"]
CMD ["importer.news"]

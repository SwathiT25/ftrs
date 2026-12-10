# KeywordScout's CloakBrowser sidecar, built from the team's own files (upstream/trusted, unchanged) with three
# changes made here, on our side:
#  1. the base image is pinned (upstream says FROM cloakhq/cloakbrowser = whatever "latest" is that day);
#  2. the browser is launched through the gateway explicitly (proxy_shim.py): upstream calls launch() without a
#     proxy, and CloakBrowser only passes --proxy-server when launch(proxy=...) is given;
#  3. versions locked. The licence key (CLOAKBROWSER_LICENSE_KEY, free, from cloakbrowser.dev) comes from the lane's
#     secrets; without it every fetch fails, exactly as on the live server since 0.7.x (G-74).
# build: docker build -f lanes/news/sidecars/cloakbrowser.Dockerfile lanes/news   (context = the lane directory)
FROM cloakhq/cloakbrowser@sha256:77bdb67e5c139ed8e08982f45128d83490bbb83128fe0d1e7bc6054d0f43cf5c
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.165.0 "uvicorn[standard]==0.55.0"
COPY upstream/trusted/backend/url_classifier.py /app/url_classifier.py
COPY upstream/trusted/cloakbrowser_service/server.py /app/server.py
COPY sidecars/proxy_shim.py /opt/fortress/sitecustomize.py
ENV PYTHONPATH=/opt/fortress CLOAKBROWSER_AUTO_UPDATE=false
EXPOSE 8801
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8801"]

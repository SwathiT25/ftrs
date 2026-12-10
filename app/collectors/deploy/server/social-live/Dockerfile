# Social lane image for the live-copy run: the git image + the Python packages of every requirements file in the live tree.
FROM fortress/collector-social:dev
USER root
COPY . /tmp/live-reqs
RUN cd /tmp/live-reqs && for r in $(find . -name "requirements*.txt" ! -name "*dev*"); do pip install --no-cache-dir -r "$r" >/tmp/pip.log 2>&1 && echo "ok $r" || echo "WARN $r"; done; pip install --no-cache-dir phonenumbers; rm -rf /tmp/live-reqs
# sitecustomize.py sits next to this Dockerfile, not in the live tree (the build context): images.sh passes it as the
# named context "site" (docker build --build-context site=collectors/deploy/server/social-live ...)
COPY --from=site sitecustomize.py /opt/venv/lib/python3.12/site-packages/sitecustomize.py
USER fc

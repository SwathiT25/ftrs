FROM cloakhq/cloakbrowser

WORKDIR /app

RUN pip install --no-cache-dir fastapi "uvicorn[standard]"

# Reuse the main app's stdlib-only URL classifier for challenge-page
# detection instead of duplicating the regexes here.
COPY backend/url_classifier.py /app/url_classifier.py
COPY cloakbrowser_service/server.py /app/server.py

EXPOSE 8801

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8801"]

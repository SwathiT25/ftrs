# What runs TODAY on chaisvr (02/12/2026, read-only `pip freeze` over SSH)

These are the Q-X19 answer the owners were asked for. Each tool on the server has its OWN venv:

| Tool | Server venv | File | vs our tested image |
|---|---|---|---|
| GDELT | `Articles/gdelt_scraper/gdelt_scraper/venv` (Py 3.12.3) | `gdelt-venv.txt` | 27 of 36 shared packages differ; 7 only on the server (babel, ijson, justext, lxml-html-clean, pyee, six, tld) |
| KeywordScout | `website-scraper/.venv` | `trusted.txt` | 28 of 84 differ; **SQLAlchemy 2.1.8 + psycopg 3.3.9** (our image pins <2.1 because psycopg 3 is missing from its requirements: the server simply has it installed, G-63) |
| ACLED | `acled_scraper/.venv` | `acled.txt` | not in our image yet (G-73) |

Social: `../../social/locks/server/system.txt` (50 of 97 differ, 18 only on the server; Playwright 1.62 vs our 1.49).

**After the demo (not before: the demo runs on the current images):** give KeywordScout and ACLED their own venvs in
the news image, build every venv with `PIP_CONSTRAINT=<these files>`, install the Playwright browsers that match each
venv's Playwright version, rebuild news/social with a new tag, re-run the shadow comparison, then retag. Drop the GPU
packages from the social lock (faiss-gpu, nvidia-*): embedding moves to the app side (G-68).

"""
Per-site/per-platform scraping adapters.

See backend/adapters/README.md for the contract, and plan.md at the repo
root for why this exists: the generic crawl pipeline (queue_manager.py /
crawler.py) works, but ~60 different news sites have too many divergent
layouts and bot-defenses for one generic strategy to reliably cover all of
them. Adapters let specific domains bypass the generic HTML-crawl pipeline
entirely in favor of a structured API (WordPress REST, Quintype JSON,
RSS/Atom) or a declarative HTML spec, while every domain with no adapter
keeps using the exact same generic pipeline as before -- zero regression.
"""

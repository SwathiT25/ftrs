"""Model serving for the news-intelligence pipeline.
  serving/server.py : GPU model server (FastAPI) - run on the machine that holds the weights
  serving/client.py : HTTP client + remote drop-ins - used by run_daily.py on any other machine when MODEL_BACKEND=remote
See serving/README.md."""

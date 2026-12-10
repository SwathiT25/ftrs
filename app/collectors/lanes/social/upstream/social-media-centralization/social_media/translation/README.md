# DB Ingestion - Translation Pipeline

A robust, multi-threaded database translation pipeline that scans target PostgreSQL tables, identifies translatable text columns, and processes them concurrently to translate the content into English.

## Features

- **Parallel Processing Workflow**:
  - **Tables in Parallel**: Concurrently queries and processes multiple tables using isolated, thread-safe database connections.
  - **Shared Translation Pool**: Processes row-level translations concurrently across all tables via a shared thread pool, bounded by `MAX_WORKERS` to prevent overloading the translation API/GPU backend.
- **Smart English Mappings**:
  - Automatically identifies rows that are already in the target language (e.g. English) and copies their values directly in SQL, avoiding expensive API requests.
- **Retry with Backoff**:
  - Includes a resilient HTTP translation client that automatically handles transient server errors (e.g. circuit-breaker timeouts) by pausing and retrying.
- **Schema Auto-Migration**:
  - Inspects tables and automatically provisions missing tracking columns like `translated_<column>` and `detected_language`.

## Architecture & Code Structure

- **[run.py](file:///c:/Users/home/Desktop/Social%20Media/Translation/Model-Testing/DB-ingestion/translation_pipeline/run.py)**: Orchestrates the parallel execution using Python's `concurrent.futures`. Establishes the thread pools and manages the transaction commit flow.
- **[db.py](file:///c:/Users/home/Desktop/Social%20Media/Translation/Model-Testing/DB-ingestion/translation_pipeline/db.py)**: Handles all PostgreSQL metadata operations, column check/creation, query generation, and database utility wrappers.
- **[translate_client.py](file:///c:/Users/home/Desktop/Social%20Media/Translation/Model-Testing/DB-ingestion/translation_pipeline/translate_client.py)**: A thread-safe API client that wraps calls to the `/translate` endpoint, handling request formatting, error logging, and retry logic.
- **[config.py](file:///c:/Users/home/Desktop/Social%20Media/Translation/Model-Testing/DB-ingestion/translation_pipeline/config.py)**: Loads configuration from `.env` and defines candidate text fields (e.g. `text`, `caption`, `description`, etc.) to parse.

## Installation & Setup

1. **Install Dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure Environment**:
   Copy `.env.example` to `.env` and adjust the variables:
   ```ini
   DB_HOST=localhost
   DB_NAME=DemoDB
   DB_USER=postgres
   DB_PASSWORD=your_password
   DB_PORT=5432

   TRANSLATE_SERVICE_URL=http://localhost:8048
   TARGET_LANG=en
   ```

## Running the Pipeline

Simply execute the main orchestration file:
```bash
python run.py
```

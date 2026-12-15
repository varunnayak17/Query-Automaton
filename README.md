# Analytics AI

Ask questions about your database in plain English and get SQL, charts and tables back. Everything runs locally: a small Flask bridge talks to your MySQL or ClickHouse server, and a local LLM (via [Ollama](https://ollama.com)) writes the queries. No data leaves your machine.

 Features

- Natural-language to SQL for **MySQL** and **ClickHouse**
- Reads your real schema, foreign keys and views to build correct joins
- Profiles your data (row counts, date ranges, sample values) so the model filters on values that actually exist
- Tests the generated SQL and automatically retries on errors or empty results
- Read-only by design: only `SELECT`, `WITH`, `SHOW`, `DESCRIBE` and `EXPLAIN` are allowed
- Optional business glossary so the AI follows your company's definitions
- Caches profiles and answers, and keeps the model loaded for fast repeat queries

 Project structure

| File | Purpose |
|------|---------|
| `index.html` | Browser frontend |
| `mysql_bridge.py` | Flask backend that connects the browser to your database and to Ollama |
| `ai_engine.py` | Table ranking, data profiling, SQL generation and self-correction |
| `business_glossary.json` | *(optional, not included)* Your own business term definitions |

 Requirements

- Python 3.9+
- A running MySQL or ClickHouse server
- [Ollama](https://ollama.com/download) with a coding model installed

 Setup

1. Install Ollama from https://ollama.com/download, then pull a model:
   ```bash
   ollama pull qwen2.5-coder:7b
   ```
   A smaller model such as `qwen2.5-coder:3b` is faster on machines without a GPU.

2. Install the Python dependencies:
   ```bash
   pip install flask flask-cors mysql-connector-python
   ```

3. Start the backend:
   ```bash
   python mysql_bridge.py
   ```

4. Open the app at http://127.0.0.1:8000, enter your database details, select a database and start asking questions.
<img width="1894" height="946" alt="image" src="https://github.com/user-attachments/assets/9905341d-0437-44ee-ad2e-8b8c8554633f" />

Configuration

Set these environment variables if you don't want to type credentials into the UI:

| Variable | Default | Description |
|----------|---------|-------------|
| `MYSQL_HOST` | `127.0.0.1` | MySQL host |
| `MYSQL_PORT` | `3306` | MySQL port |
| `MYSQL_USER` | `root` | MySQL user |
| `MYSQL_PASSWORD` | *(empty)* | MySQL password |
| `CLICKHOUSE_URL` | `http://localhost:8123` | ClickHouse HTTP endpoint |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama server |
| `OLLAMA_MODEL` | `qwen2.5-coder:7b` | Model used to write SQL |

Business glossary (optional)

Create `business_glossary.json` next to `ai_engine.py` to teach the AI your terms, keyed by database name:

```json
{
  "my_database": {
    "sales": "Use the invoice_amount column in the invoices table",
    "active customer": "A customer with a purchase in the last 12 months"
  }
}
```

 Notes

- This app is meant to run **locally**. GitHub Pages can host `index.html`, but the Python backend and Ollama must run on your own machine.
- Use a database account with **read-only permissions** for extra safety.
- Run the server on `127.0.0.1` (not `0.0.0.0`) so it is only reachable from your own computer.
- Never commit passwords, `.env` files or private glossary data to the repo.

 Troubleshooting

- **Slow answers:** run `ollama ps` to check the model is using your GPU, or switch to a smaller model.
- **"Ollama did not answer":** make sure Ollama is running and the model is pulled.
- **Connection errors:** check the host, port and credentials, and that your database server is running.

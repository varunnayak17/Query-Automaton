# Analytics AI

Ask questions about your database in plain English and get SQL, charts and tables back. Everything runs locally: a small Flask bridge talks to your MySQL or ClickHouse server, and a local LLM (via [Ollama](https://ollama.com)) writes the queries. **No data leaves your machine.**
<img width="1894" height="946" alt="image" src="https://github.com/user-attachments/assets/5671f027-7ab9-4669-a585-1a425c77d275" />

## Features

- Natural-language to SQL for **MySQL** and **ClickHouse**
- Reads your real schema, foreign keys and views to build correct joins
- Profiles your data (row counts, date ranges, sample values) so the model filters on values that actually exist
- Tests the generated SQL and automatically retries on errors or empty results
- Read-only by design: only `SELECT`, `WITH`, `SHOW`, `DESCRIBE` and `EXPLAIN` are allowed
- Optional business glossary so the AI follows your company's definitions
- Caches profiles and answers, and keeps the model loaded for fast repeat queries

## How it works

### 1. Ask a question and generate SQL
<img width="1425" height="682" alt="image" src="https://github.com/user-attachments/assets/c2b74086-a1c8-427d-a1b9-1e906127a07f" />

![Generate SQL](generate_sql.png)

- **Pick a database:** the header shows the engine (MySQL or ClickHouse) and the selected database (`demo_sales_db` here). The green dot and "Local AI · qwen2.5-coder:7b" show the local model is online.
- **Describe what you need:** type a request in plain English, for example *"total sales of latest 3 years based on workshop"*. You can also use the microphone or press `Ctrl + Enter`.
- **Get SQL automatically:** the AI reads your schema, picks the right tables, joins them on their keys, applies the 3-year date filter, groups the results and sorts them.
- **Review before running:** the SQL is shown in an editable box with **Copy** and **Execute Query** buttons, so nothing runs until you approve it.
- **Quick starts:** the "Try:" chips offer example prompts.
- **History:** the **Recent Queries** panel lists your last 10 requests with the database, row count and time.

### 2. See the results as charts and numbers


<img width="385" height="186" alt="image" src="https://github.com/user-attachments/assets/90aada99-ae87-4afd-b3c8-94d79fd4224d" />

- **Summary cards:** rows returned, execution time, and the total and average of the numeric column.
- **Automatic chart:** results appear as a bar chart. You can switch the chart type and choose the X and Y columns.
- **Hover details:** hovering over a bar shows its exact value.
- **Explain Result:** asks the AI to describe the findings in plain language.
- **CSV:** downloads the result table.
- **Add to Dashboard:** saves the chart to the Dashboards tab so you can build a dashboard of your key numbers.

## Project structure

| File | Purpose |
|------|---------|
| `index.html` | Browser frontend |
| `mysql_bridge.py` | Flask backend that connects the browser to your database and to Ollama |
| `ai_engine.py` | Table ranking, data profiling, SQL generation and self-correction |
| `business_glossary.json` | *(optional, not included)* Your own business term definitions |

## Requirements

- Python 3.9+
- A running MySQL or ClickHouse server
- [Ollama](https://ollama.com/download) with a coding model installed

## Setup

1. **Install Ollama** from https://ollama.com/download, then pull a model:
   ```bash
   ollama pull qwen2.5-coder:7b
   ```
   A smaller model such as `qwen2.5-coder:3b` is faster on machines without a GPU.

2. **Install the Python dependencies:**
   ```bash
   pip install flask flask-cors mysql-connector-python
   ```

3. **Start the backend:**
   ```bash
   python mysql_bridge.py
   ```

4. **Open the app** at http://127.0.0.1:8000, enter your database details, select a database and start asking questions.

## Configuration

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

## Business glossary (optional)

Create `business_glossary.json` next to `ai_engine.py` to teach the AI your terms, keyed by database name:

```json
{
  "my_database": {
    "sales": "Use the invoice_amount column in the invoices table",
    "active customer": "A customer with a purchase in the last 12 months"
  }
}
```

## Notes

- This app is meant to run **locally**. GitHub Pages can host `index.html`, but the Python backend and Ollama must run on your own machine.
- Use a database account with **read-only permissions** for extra safety.
- Run the server on `127.0.0.1` (not `0.0.0.0`) so it is only reachable from your own computer.
- Never commit passwords, `.env` files or private glossary data to the repo.

## Troubleshooting

- **Slow answers:** run `ollama ps` to check the model is using your GPU, or switch to a smaller model.
- **"Ollama did not answer":** make sure Ollama is running and the model is pulled.
- **Connection errors:** check the host, port and credentials, and that your database server is running.

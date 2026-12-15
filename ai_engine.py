"""
Smarter local AI layer for Analytics AI (Ollama only, nothing leaves your network).

1. Ranks tables by whole words, and pushes down empty / stage / backup tables
2. Profiles the real data (row counts, date ranges, sample values)
3. Tests the generated SQL and asks the model to correct errors or empty results
4. Caches profiles and answers, and keeps the model loaded between requests
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")
GLOSSARY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "business_glossary.json")

MAX_TABLES = 8
MAX_COLS = 40
MAX_ATTEMPTS = 3
CACHE_SECONDS = 600
_cache = {}

SYNONYMS = {
    "sales": ["sale", "invoice", "bill", "billing", "revenue", "booking", "order", "amount", "amt"],
    "customer": ["client", "buyer", "lead", "enquiry", "inquiry", "contact"],
    "vehicle": ["car", "model", "variant", "vin", "chassis", "registration"],
    "service": ["workshop", "repair", "jobcard", "maintenance", "labour", "labor", "parts"],
    "call": ["agent", "cre", "disposition", "followup"],
    "branch": ["location", "showroom", "outlet", "dealer", "city", "region"],
}
STOP = {"the", "for", "and", "with", "from", "show", "give", "last", "past", "year", "years", "month",
        "months", "day", "days", "total", "top", "all", "per", "wise", "list", "get", "data", "records"}
JUNK_TABLE = re.compile(r"(stage\d*|staging|backup|bkp|bak|_old|temp|tmp|migration|test|copy|_log)", re.I)
FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke|rename|"
                       r"outfile|dumpfile|load_file|sleep|benchmark)\b", re.I)


def words(name):
    """'psfCallHistory_stage1' -> {'psf', 'call', 'history', 'stage'}."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return {w.rstrip("s") if len(w) > 3 else w for w in re.findall(r"[a-z]+", spaced.lower())}


def load_glossary(database):
    """Optional business meanings, keyed by database name."""
    try:
        with open(GLOSSARY_FILE, encoding="utf-8") as fh:
            return json.load(fh).get(database, {})
    except FileNotFoundError:
        return {}
    except Exception as exc:
        print(f"business_glossary.json ignored: {exc}")
        return {}


def rank_tables(schema, requirement, row_counts, glossary_text=""):
    asked = words(requirement) - STOP
    expanded = set()
    for key, syns in SYNONYMS.items():
        group = words(" ".join([key] + syns))
        if asked & group:
            expanded |= group
    scored = []
    for table, cols in schema.items():
        t_words = words(table)
        col_words = set().union(*[words(c["name"]) for c in cols]) if cols else set()
        flat = table.lower().replace("_", "")
        score = 10 * len(asked & t_words) + 4 * len(expanded & t_words)
        score += 3 * len(asked & col_words) + len(expanded & col_words)
        score += 5 * sum(1 for w in asked if len(w) > 3 and w in flat)
        if table.lower() in requirement.lower():
            score += 40
        else:
            if JUNK_TABLE.search(table):
                score -= 15
            if row_counts.get(table) == 0:
                score -= 30
        if re.search(rf"\b{re.escape(table)}\b", glossary_text, re.I):
            score += 50
        scored.append((score, row_counts.get(table) or 0, table))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [t for _, _, t in scored]


def quote(name):
    return "`" + str(name).replace("`", "``") + "`"


def row_counts_for(run, engine, database):
    safe = database.replace("\\", "\\\\").replace("'", "''")
    sql = (f"SELECT TABLE_NAME AS t, TABLE_ROWS AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA = '{safe}'"
           if engine == "mysql" else
           f"SELECT name AS t, total_rows AS n FROM system.tables WHERE database = '{safe}'")
    try:
        # MySQL counts are estimates, and views report NULL (unknown)
        return {r["t"]: int(r["n"]) for r in run(sql, 1000) if r.get("n") is not None}
    except Exception as exc:
        print(f"Row counts unavailable: {exc}")
        return {}


def profile_table(run, table, cols):
    """Date ranges plus sample values of short text columns. Failures are skipped."""
    notes = []
    dates = [c["name"] for c in cols if re.search("DATE|TIMESTAMP", c.get("type", ""), re.I)][:4]
    for col in dates:
        try:
            r = run(f"SELECT MIN({quote(col)}) AS lo, MAX({quote(col)}) AS hi FROM {quote(table)}", 1)[0]
            notes.append(f"{col}: {str(r['lo'])[:10]} to {str(r['hi'])[:10]}" if r["hi"] else f"{col}: always NULL")
        except Exception:
            pass
    texts = [c["name"] for c in cols
             if re.search("CHAR|ENUM|STRING", c.get("type", ""), re.I)
             and re.search("type|status|category|disposition|branch|location|source", c["name"], re.I)][:4]
    for col in texts:
        try:
            rows = run(f"SELECT DISTINCT v FROM (SELECT {quote(col)} AS v FROM {quote(table)} LIMIT 2000) AS s LIMIT 8", 8)
            vals = [str(r["v"])[:30] for r in rows if r["v"] not in (None, "")]
            if vals:
                notes.append(f"{col} values: {', '.join(vals)}")
        except Exception:
            pass
    return notes


def build_context(run, engine, database, requirement, schema, relationships, views):
    glossary = load_glossary(database)
    glossary_text = json.dumps(glossary)
    key = ("profile", engine, database)
    hit = _cache.get(key)
    if not hit or time.time() - hit["at"] > CACHE_SECONDS:
        hit = _cache[key] = {"at": time.time(), "counts": row_counts_for(run, engine, database), "tables": {}}

    ranked = rank_tables(schema, requirement, hit["counts"], glossary_text)
    chosen = ranked[:MAX_TABLES]
    for rel in relationships:  # keep direct join partners
        for a, b in ((rel.get("leftTable"), rel.get("rightTable")), (rel.get("rightTable"), rel.get("leftTable"))):
            if a in chosen[:3] and b in schema and b not in chosen and len(chosen) < MAX_TABLES + 3:
                chosen.append(b)

    # include lookup tables (workshop_id -> workshop) so the model can show names
    def stem(name):
        return re.sub(r"(master|id|s)+$", "", name.lower().replace("_", ""))
    used = {stem(c["name"]) for t in chosen[:3] for c in schema[t]}
    for table, cols in schema.items():
        if (table not in chosen and len(stem(table)) > 2 and stem(table) in used and not JUNK_TABLE.search(table)
                and any("name" in c["name"].lower() for c in cols) and len(chosen) < MAX_TABLES + 6):
            chosen.append(table)

    asked = words(requirement)
    lines = []
    for i, table in enumerate(chosen):
        cols = schema[table]
        # In wide tables keep keys, dates, money and asked-for columns first
        cols = sorted(cols, key=lambda c: 0 if (c.get("key") or words(c["name"]) & asked or re.search(
            "date|amount|amt|total|price|revenue|bill|invoice|type|status", c["name"] + c.get("type", ""), re.I)) else 1)[:MAX_COLS]
        col_text = ", ".join(f"{c['name']} {c.get('type', '')}{' ' + c['key'] if c.get('key') else ''}" for c in cols)
        count = hit["counts"].get(table)
        size = f" (~{count} rows)" if count is not None else ""
        lines.append(f"TABLE {table}{' [VIEW]' if table in views else ''}{size}: {col_text}")
        if i < 5:
            if table not in hit["tables"]:
                hit["tables"][table] = profile_table(run, table, schema[table])
            lines.extend(f"    {n}" for n in hit["tables"][table])

    joins = [f"{r['leftTable']}.{r['leftCol']} = {r['rightTable']}.{r['rightCol']}" for r in relationships
             if r.get("leftTable") in chosen and r.get("rightTable") in chosen]
    if joins:
        lines.append("FOREIGN KEYS: " + "; ".join(joins))
    if glossary:
        lines.append("BUSINESS MEANINGS (always follow these): " + glossary_text)
    return "\n".join(lines), chosen


def ask_ollama(messages, model):
    payload = {
        "model": model, "stream": False, "format": "json", "keep_alive": "30m",
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 700},
        "messages": messages,
    }
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))["message"]["content"]
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Ollama did not answer on {OLLAMA_URL}. Check it is running and run: ollama pull {model} ({exc})")


def read_only_problem(sql):
    bare = re.sub(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`[^`]*`", "''", sql)
    if not re.match(r"\s*(select|with)\b", bare, re.I):
        return "Only SELECT or WITH queries are allowed."
    if ";" in bare or FORBIDDEN.search(bare):
        return "The query contains a forbidden keyword or more than one statement."
    return None


def is_empty(rows):
    """No rows, or a single aggregate row that is all NULL / 0."""
    return not rows or (len(rows) == 1 and all(v in (None, 0) for v in rows[0].values()))


def generate(run, engine, database, requirement, schema, relationships=None, views=None,
             model=None, broken_sql="", error="", llm=ask_ollama):
    """run(sql, max_rows) -> list of dict rows, read-only. Returns the plan for the UI."""
    model = model or DEFAULT_MODEL
    relationships, views = relationships or [], views or []
    if not schema:
        raise RuntimeError("No schema loaded. Select a drill again.")

    cache_key = ("answer", engine, database, model, requirement.lower().strip(),
                 json.dumps([schema, load_glossary(database)], sort_keys=True))
    hit = _cache.get(cache_key)
    if hit and not broken_sql and time.time() - hit["at"] < CACHE_SECONDS:
        return hit["plan"]

    context, chosen = build_context(run, engine, database, f"{requirement} {broken_sql}", schema, relationships, views)
    dialect = "MySQL 8" if engine == "mysql" else "ClickHouse"
    system = (
        f"You are a senior {dialect} analyst. Write ONE read-only SELECT (or WITH) query.\n"
        "Rules:\n"
        "- Use only the tables and columns listed. Never invent names.\n"
        "- 'sales', 'revenue' or 'amount' means a money column. Never sum ids, file sizes, durations or counters.\n"
        "- If no money column fits, count records instead and say so in 'note'.\n"
        "- Prefer a single table. Join only on a foreign key or a clearly matching key.\n"
        "- Avoid empty, stage and backup tables. Check the date ranges before filtering on a date.\n"
        "- Filter text columns only with values shown in the sample values or given by the user.\n"
        "- Show names, not ids: LEFT JOIN the lookup table and select its name column.\n"
        "- Add LIMIT 100 to detail lists.\n"
        'Reply as JSON: {"sql": "...", "chartType": "bar|line|pie|table", "note": "one sentence on the assumptions made"}'
    )
    user = f"Database: {database}\n{context}\n\nRequirement: {requirement}"
    if broken_sql:
        user += f"\n\nThis SQL failed:\n{broken_sql}\nError: {error}\nFix it."
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    best, problem = None, "The model returned no usable SQL."
    for attempt in range(1, MAX_ATTEMPTS + 1):
        reply = llm(messages, model)
        try:
            data = json.loads(reply)
            sql = data["sql"].strip().rstrip(";").strip()
        except Exception:
            data, sql = None, ""
        feedback = "Reply with valid JSON containing a 'sql' string."
        if sql:
            feedback = read_only_problem(sql)
            if not feedback:
                try:
                    rows = run(sql, 5)
                    if not is_empty(rows):
                        best = (data, sql, "tested: returns data", attempt)
                        break
                    best = (data, sql, "tested: runs, but returns no data", attempt)
                    feedback = ("The query ran but returned no data. Check the table choice, date column, "
                                "date range, joins and filter values. If the data really is absent, keep the query.")
                except Exception as exc:
                    if re.search(r"max_execution_time|maximum statement execution|timed out|timeout", str(exc), re.I):
                        best = (data, sql, "not tested: the test run took too long", attempt)
                        break
                    feedback = f"Database error: {exc}"
        problem = feedback
        messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": feedback}]

    if not best:
        raise RuntimeError(f"No working query after {MAX_ATTEMPTS} attempts. Last problem: {problem}")

    data, sql, status, attempt = best
    note = str(data.get("note") or "")
    plan = {
        "sql": sql + ";",
        "chartType": data.get("chartType") if data.get("chartType") in ("bar", "line", "pie", "table") else "table",
        "status": status,
        "attempts": attempt,
        "model": model,
        "tablesConsidered": chosen, 
        "explain": {
            "whatItDoes": note or f"Answers: {requirement}",
            "businessLogic": "Check the WHERE and GROUP BY clauses against your business rules.",
            "tablesAndColumns": f"Tables considered: {', '.join(chosen)}",
            "joinsAndCalculations": "See the SQL above.",
            "howToInterpret": f"Generated by {model} ({status}, attempt {attempt}).",
        },
    }
    if status == "tested: returns data":
        _cache[cache_key] = {"at": time.time(), "plan": plan}
    return plan
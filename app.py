"""
Natural Language Database Interface - Flask Backend (Ollama Edition)
=====================================================================
Uses Ollama (local LLM) — no API key, no quota, no internet required.
Models available: llama3:latest, gemma:latest

Architecture:
  Browser → Flask API → Ollama (local LLM) → MariaDB
                     ↑________________________↓ (results flow back)
"""

from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv
import ollama
import mysql.connector
from mysql.connector import Error
import os
import re
from datetime import datetime

# ─── Load .env file ───────────────────────────────────────────────────────────
load_dotenv()

# ─── App Initialization ───────────────────────────────────────────────────────
app = Flask(__name__)
CORS(app)

# ─── Database Configuration ───────────────────────────────────────────────────
DB_CONFIG = {
    "host":     os.getenv("DB_HOST",     "localhost"),
    "user":     os.getenv("DB_USER",     "root"),
    "password": os.getenv("DB_PASSWORD", "1234"),
    "database": os.getenv("DB_NAME",     "company_db"),
    "port":     int(os.getenv("DB_PORT", 3306)),
}

# ─── Ollama Model Configuration ───────────────────────────────────────────────
# Using llama3:latest — better at SQL than gemma
# Change to "gemma:latest" if you prefer
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3:latest")

# ─── Database Schema Context (MCP — Model Context Protocol) ──────────────────
# This full schema description is the "context" we inject into the LLM prompt
# so it understands our database before generating SQL queries.

DB_SCHEMA_CONTEXT = """You are a MariaDB SQL expert. You have access to a database called 'company_db'.

TABLE SCHEMAS:
==============

1. employees
   - id          INT AUTO_INCREMENT PRIMARY KEY
   - name        VARCHAR(100)   example: "Alice Johnson"
   - department  VARCHAR(50)    values: "Engineering", "Sales", "HR", "Marketing"
   - salary      DECIMAL(10,2)  annual salary in USD
   - age         INT
   - hire_date   DATE           example: "2021-03-15"
   - is_active   TINYINT(1)     1 = active, 0 = inactive
   - skills      TEXT           comma-separated: "Python,JavaScript,React"

2. products
   - id          INT AUTO_INCREMENT PRIMARY KEY
   - name        VARCHAR(150)
   - category    VARCHAR(50)    values: "Electronics", "Furniture", "Software"
   - price       DECIMAL(10,2)
   - stock       INT
   - rating      DECIMAL(3,1)   range: 1.0 to 5.0

3. sales
   - id             INT AUTO_INCREMENT PRIMARY KEY
   - product_name   VARCHAR(150)
   - employee_name  VARCHAR(100)
   - amount         DECIMAL(10,2)
   - sale_date      DATE
   - region         VARCHAR(50)   values: "North", "South", "East", "West"

TASK: Convert the user question into a valid MariaDB SQL SELECT query.

STRICT RULES:
- Output ONLY the raw SQL query — no explanation, no markdown, no backticks
- Use LIKE '%value%' for text searches
- Use COUNT(), AVG(), SUM(), MAX(), MIN() for aggregations
- Always include LIMIT 20 unless user asks for all results or a count
- For is_active: 1 = active/true, 0 = inactive/false
- For skills: use LIKE '%skill%'
- NEVER generate INSERT, UPDATE, DELETE, DROP, ALTER, or CREATE statements
- Output must start with SELECT"""

# ─── Database Connection ──────────────────────────────────────────────────────

def get_connection():
    return mysql.connector.connect(**DB_CONFIG)

# ─── Database Setup & Seeding ─────────────────────────────────────────────────

def setup_database():
    config_no_db = {k: v for k, v in DB_CONFIG.items() if k != "database"}
    conn   = mysql.connector.connect(**config_no_db)
    cursor = conn.cursor()

    cursor.execute(f"CREATE DATABASE IF NOT EXISTS {DB_CONFIG['database']}")
    cursor.execute(f"USE {DB_CONFIG['database']}")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS employees (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            name        VARCHAR(100)   NOT NULL,
            department  VARCHAR(50)    NOT NULL,
            salary      DECIMAL(10,2)  NOT NULL,
            age         INT            NOT NULL,
            hire_date   DATE           NOT NULL,
            is_active   TINYINT(1)     NOT NULL DEFAULT 1,
            skills      TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            name        VARCHAR(150)   NOT NULL,
            category    VARCHAR(50)    NOT NULL,
            price       DECIMAL(10,2)  NOT NULL,
            stock       INT            NOT NULL DEFAULT 0,
            rating      DECIMAL(3,1)   NOT NULL DEFAULT 0.0
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sales (
            id             INT AUTO_INCREMENT PRIMARY KEY,
            product_name   VARCHAR(150)  NOT NULL,
            employee_name  VARCHAR(100)  NOT NULL,
            amount         DECIMAL(10,2) NOT NULL,
            sale_date      DATE          NOT NULL,
            region         VARCHAR(50)   NOT NULL
        )
    """)

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM employees")
    if cursor.fetchone()[0] == 0:
        print("🌱 Seeding sample data...")

        employees = [
            ("Alice Johnson",  "Engineering", 95000.00,  32, "2020-03-15", 1, "Python,JavaScript,React"),
            ("Bob Smith",      "Engineering", 88000.00,  28, "2021-07-01", 1, "Java,Spring Boot,Docker"),
            ("Carol White",    "Sales",       72000.00,  35, "2019-11-20", 1, "CRM,Negotiation"),
            ("David Brown",    "HR",          65000.00,  40, "2018-06-10", 1, "Recruiting,HRIS"),
            ("Eva Martinez",   "Marketing",   78000.00,  30, "2022-01-05", 1, "SEO,Content,Analytics"),
            ("Frank Lee",      "Engineering", 102000.00, 38, "2017-09-14", 1, "C++,Rust,Systems Programming"),
            ("Grace Kim",      "Sales",       69000.00,  26, "2023-02-28", 1, "Cold Calling,Salesforce"),
            ("Henry Wilson",   "Marketing",   81000.00,  33, "2021-05-17", 0, "Brand Strategy,PR"),
            ("Iris Chen",      "Engineering", 97000.00,  29, "2020-08-22", 1, "ML,Python,TensorFlow"),
            ("Jake Taylor",    "HR",          60000.00,  24, "2023-09-01", 1, "Onboarding,Payroll"),
        ]
        cursor.executemany("""
            INSERT INTO employees (name, department, salary, age, hire_date, is_active, skills)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, employees)

        products = [
            ("Laptop Pro X",            "Electronics", 1299.99, 45,  4.7),
            ("Wireless Mouse",          "Electronics", 29.99,   200, 4.3),
            ("Standing Desk",           "Furniture",   499.00,  20,  4.5),
            ("CRM Suite Pro",           "Software",    79.99,   999, 4.1),
            ("4K Monitor",              "Electronics", 599.00,  30,  4.6),
            ("Noise-Cancel Headphones", "Electronics", 349.00,  60,  4.8),
            ("Ergonomic Chair",         "Furniture",   799.00,  15,  4.4),
            ("Analytics Platform",      "Software",    199.99,  999, 3.9),
        ]
        cursor.executemany("""
            INSERT INTO products (name, category, price, stock, rating)
            VALUES (%s, %s, %s, %s, %s)
        """, products)

        sales = [
            ("Laptop Pro X",            "Carol White", 6499.95, "2024-01-15", "North"),
            ("4K Monitor",              "Grace Kim",   1798.00, "2024-01-22", "South"),
            ("CRM Suite Pro",           "Carol White", 959.88,  "2024-02-03", "North"),
            ("Ergonomic Chair",         "Grace Kim",   3196.00, "2024-02-14", "East"),
            ("Laptop Pro X",            "Carol White", 3899.97, "2024-03-01", "West"),
            ("Wireless Mouse",          "Grace Kim",   299.90,  "2024-03-10", "South"),
            ("Standing Desk",           "Carol White", 1497.00, "2024-03-25", "North"),
            ("Noise-Cancel Headphones", "Grace Kim",   698.00,  "2024-04-05", "East"),
        ]
        cursor.executemany("""
            INSERT INTO sales (product_name, employee_name, amount, sale_date, region)
            VALUES (%s, %s, %s, %s, %s)
        """, sales)

        conn.commit()
        print("✅ Sample data inserted successfully.")
    else:
        print("✅ Database already populated — skipping seed.")

    cursor.close()
    conn.close()


# ─── LLM Query Translation (MCP Core) ─────────────────────────────────────────

def natural_language_to_sql(user_question: str) -> str:
    """
    MCP Pattern with Ollama (local LLM):

    1. DB_SCHEMA_CONTEXT is injected as the system message (the "context")
    2. The user question is the user message
    3. llama3 returns a raw SQL SELECT statement
    4. We strip any accidental markdown and execute it

    Ollama advantages over cloud APIs:
    - No API key needed
    - No quota limits
    - No internet required
    - Completely free and private
    """
    response = ollama.chat(
        model=OLLAMA_MODEL,
        messages=[
            {"role": "system", "content": DB_SCHEMA_CONTEXT},
            {"role": "user",   "content": f"Convert this to SQL: {user_question}"}
        ],
        options={
            "temperature": 0.1,   # low = more deterministic SQL output
            "num_predict": 300,   # SQL queries don't need many tokens
        }
    )

    sql = response["message"]["content"].strip()

    # Strip markdown code fences if the model wraps in ```sql ... ```
    sql = re.sub(r"```(?:sql)?", "", sql, flags=re.IGNORECASE).strip().rstrip("`").strip()

    # If model added explanation before/after SQL, extract just the SELECT
    lines = sql.split("\n")
    sql_lines = []
    in_sql = False
    for line in lines:
        if line.strip().upper().startswith("SELECT"):
            in_sql = True
        if in_sql:
            # Stop at blank line after SQL or at explanatory text
            if sql_lines and line.strip() == "":
                break
            sql_lines.append(line)

    if sql_lines:
        sql = "\n".join(sql_lines).strip()

    return sql


def is_safe_sql(sql: str) -> bool:
    """Only allow SELECT statements — block all write/DDL operations."""
    forbidden = [
        "INSERT", "UPDATE", "DELETE", "DROP", "ALTER",
        "TRUNCATE", "CREATE", "REPLACE", "GRANT", "REVOKE"
    ]
    upper = sql.upper().strip()
    return upper.startswith("SELECT") and not any(kw in upper for kw in forbidden)


# ─── Query Executor ───────────────────────────────────────────────────────────

def execute_sql(sql: str) -> list:
    """Executes SQL and returns rows as JSON-serializable dicts."""
    conn   = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute(sql)
    results = cursor.fetchall()
    cursor.close()
    conn.close()

    clean = []
    for row in results:
        clean_row = {}
        for k, v in row.items():
            if hasattr(v, "__float__"):    # Decimal → float
                clean_row[k] = float(v)
            elif hasattr(v, "isoformat"):  # date → "2024-01-15"
                clean_row[k] = v.isoformat()
            else:
                clean_row[k] = v
        clean.append(clean_row)

    return clean


# ─── API Endpoints ─────────────────────────────────────────────────────────────

@app.route("/api/query", methods=["POST"])
def handle_query():
    """
    POST /api/query
    Body: { "question": "Show all engineers earning more than 90k" }
    """
    data     = request.get_json()
    question = data.get("question", "").strip()

    if not question:
        return jsonify({"error": "No question provided"}), 400

    # Step 1: Ollama translates natural language → SQL
    sql = natural_language_to_sql(question)

    # Step 2: Safety check — only allow SELECT
    if not is_safe_sql(sql):
        return jsonify({
            "error": "Generated query was not a safe SELECT statement.",
            "sql":   sql
        }), 400

    # Step 3: Execute against MariaDB
    try:
        results = execute_sql(sql)
    except Error as e:
        return jsonify({
            "error":    f"SQL execution error: {str(e)}",
            "sql":      sql,
            "question": question
        }), 500

    return jsonify({
        "question":  question,
        "sql":       sql,
        "results":   results,
        "count":     len(results),
        "timestamp": datetime.utcnow().isoformat()
    })


@app.route("/api/tables", methods=["GET"])
def list_tables():
    try:
        info   = {}
        conn   = get_connection()
        cursor = conn.cursor()
        for table in ["employees", "products", "sales"]:
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            info[table] = cursor.fetchone()[0]
        cursor.close()
        conn.close()
        return jsonify(info)
    except Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/health", methods=["GET"])
def health():
    try:
        conn = get_connection()
        conn.close()
        return jsonify({
            "status":   "ok",
            "database": DB_CONFIG["database"],
            "engine":   "MariaDB",
            "llm":      f"Ollama ({OLLAMA_MODEL})"
        })
    except Error as e:
        return jsonify({"status": "error", "message": str(e)}), 500


# ─── Entry Point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"🤖 Using LLM: {OLLAMA_MODEL} via Ollama")
    setup_database()
    app.run(debug=True, port=5000)
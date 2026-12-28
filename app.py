import os
import secrets
import time
from datetime import datetime
from io import BytesIO

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from flask import Flask, request, render_template, redirect, send_file, abort
from openpyxl import Workbook

from tracking import lookup, classify, shipment, spreadsheet, MX

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 3_000_000


def db():
    return psycopg.connect(host=os.getenv("PGHOST", "db"), dbname="tracking",
                           user="tracking", password=os.environ["POSTGRES_PASSWORD"],
                           connect_timeout=5, row_factory=dict_row)


def initialize():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS packages(
            id serial PRIMARY KEY, code text NOT NULL, year integer NOT NULL,
            status text DEFAULT 'Pendiente', history jsonb DEFAULT '[]',
            checked timestamptz, due timestamptz DEFAULT now(), error text,
            UNIQUE(code, year))""")
        conn.execute("""ALTER TABLE packages
            ADD COLUMN IF NOT EXISTS recipient text,
            ADD COLUMN IF NOT EXISTS description text""")
        conn.execute("""CREATE TABLE IF NOT EXISTS snapshots(
            package integer REFERENCES packages, queried timestamptz DEFAULT now(),
            history jsonb NOT NULL, PRIMARY KEY(package, queried))""")


@app.before_request
def protect():
    if request.path == "/health":
        return
    auth = request.authorization
    password = os.environ["APP_PASSWORD"]
    if not (password and auth and auth.type == "basic" and auth.username == "admin"
            and secrets.compare_digest((auth.password or "").encode(), password.encode())):
        return "", 401, {"WWW-Authenticate": 'Basic realm="Seguimiento"'}
    if request.method == "POST" and request.headers.get("X-Tracking") != "1":
        abort(403)


@app.get("/health")
def health():
    with db() as conn:
        conn.execute("SELECT id FROM packages LIMIT 1")
    return "ok"


@app.get("/")
def index():
    with db() as conn:
        items = conn.execute("SELECT *, due <= now() AS queued FROM packages ORDER BY id DESC").fetchall()
    for item in items:
        if item["checked"]:
            item["checked"] = item["checked"].astimezone(MX).strftime("%d/%m/%Y %H:%M")
    return render_template("index.html", items=items, year=datetime.now(MX).year)


@app.get("/plantilla.xlsx")
def template():
    book = Workbook()
    sheet = book.active
    sheet.append(["Guía", "Año", "Destinatario", "Descripción"])
    for column, width in zip("ABCD", (24, 12, 36, 56)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A2"
    for n in range(2, 1002):
        sheet.cell(n, 1).number_format = "@"
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return send_file(output, download_name="guias.xlsx", as_attachment=True)


@app.post("/guias")
def add():
    file = request.files.get("excel")
    try:
        if file:
            rows = spreadsheet(file.stream)
        else:
            key = shipment(request.form.get("code"), request.form.get("year"))
            rows = [(*key, request.form.get("recipient", "").strip() or None,
                     request.form.get("description", "").strip() or None)]
    except ValueError as exc:
        return str(exc) if str(exc).startswith(("Revisa", "Fila", "Usa", "Falta", "Excel", "Máximo", "El archivo")) else "Excel inválido", 400
    except Exception:
        return "No se pudo leer el archivo .xlsx", 400
    with db() as conn:
        with conn.cursor() as cur:
            cur.executemany("""INSERT INTO packages(code,year,recipient,description)
                VALUES(%s,%s,%s,%s) ON CONFLICT(code,year) DO UPDATE SET
                recipient=COALESCE(EXCLUDED.recipient, packages.recipient),
                description=COALESCE(EXCLUDED.description, packages.description)
                WHERE EXCLUDED.recipient IS NOT NULL OR EXCLUDED.description IS NOT NULL""", rows)
            return f"Guías únicas procesadas: {len(rows)}."


@app.post("/actualizar/<int:key>")
def refresh(key):
    with db() as conn:
        conn.execute("""UPDATE packages SET due=now() WHERE id=%s OR
                        (%s=0 AND status NOT IN ('Entregado','Recogido'))""", (key, key))
    return "Consulta en cola."


def process(conn):
    item = conn.execute("""SELECT * FROM packages WHERE due <= now()
                         ORDER BY due,id LIMIT 1""").fetchone()
    if not item:
        return False
    key = item["id"]
    try:
        rows = lookup(item["code"], item["year"])
        history = [dict(date=d.strftime("%d/%m/%Y %H:%M"), location=l, message=m)
                   for d, l, m in rows]
        error = None if rows else "Sin información para este año"
    except Exception as exc:
        print("Consulta fallida", key, type(exc).__name__, flush=True)
        history, error = [], "Error al consultar el portal"
    with conn.transaction():
        if history and history != item["history"]:
            conn.execute("INSERT INTO snapshots(package,history) VALUES (%s,%s)", (key, Jsonb(history)))
        status = classify(history[-1]["message"]) if history else item["status"]
        conn.execute("""UPDATE packages SET checked=now(), error=%s, history=%s, status=%s,
                     due=CASE WHEN %s THEN now()+interval '1 hour'
                              WHEN %s THEN NULL ELSE now()+interval '6 hours' END WHERE id=%s""",
                     (error, Jsonb(history or item["history"]), status, bool(error),
                      status in ("Entregado", "Recogido"), key))
    return True


if __name__ == "__main__":
    initialize()
    with db() as conn:
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(268441)")
        while True:
            time.sleep(4 if process(conn) else 5)

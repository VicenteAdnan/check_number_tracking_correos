import re
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo
from zipfile import ZipFile

import requests
from bs4 import BeautifulSoup
from openpyxl import load_workbook

URL = "https://www.correosdemexico.gob.mx/SSLServicios/SeguimientoEnvio/Seguimiento.aspx"
MX = ZoneInfo("America/Mexico_City")


def normalize(value):
    return unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().strip().lower()


def shipment(code, year=None):
    code = str(code or "").strip().upper()
    today = datetime.now(MX).year
    year = str(year or today).strip()
    if not re.fullmatch("[A-Z0-9]{6,13}", code) or not re.fullmatch("[0-9]{4}", year):
        raise ValueError("Revisa la guía (6 a 13 letras o números) y el año.")
    if not today - 2 <= int(year) <= today:
        raise ValueError("Usa el año actual o uno de los dos anteriores.")
    return code, int(year)


def spreadsheet(stream):
    with ZipFile(stream) as archive:
        if sum(i.file_size for i in archive.infolist()) > 20_000_000:
            raise ValueError("Excel demasiado grande.")
    book = load_workbook(stream, read_only=True)
    try:
        rows = book.worksheets[0].iter_rows(max_col=50, max_row=1002, values_only=True)
        fields = [normalize(c) for c in next(rows, ())]
        guide = next((i for i, f in enumerate(fields) if f in
                      ("guia", "numero de guia", "no. de guia", "tracking", "tracking number")), None)
        if guide is None:
            raise ValueError("Falta la columna Guía en la primera fila.")
        year = next((i for i, f in enumerate(fields) if f in ("ano", "ejercicio")), None)
        columns = {name: i for i, name in enumerate(fields)}
        result = {}
        for n, row in enumerate(rows, 2):
            if n > 1001:
                raise ValueError("Máximo 1000 filas de datos.")
            if row[guide] is not None:
                try:
                    key = shipment(row[guide], row[year] if year is not None else None)
                    metadata = result.setdefault(key, [None, None])
                    for index, name in enumerate(("destinatario", "descripcion")):
                        if name in columns:
                            value = row[columns[name]]
                            if value is not None and str(value).strip():
                                metadata[index] = str(value).strip()
                except ValueError as exc:
                    raise ValueError(f"Fila {n}. {exc}") from exc
        if not result:
            raise ValueError("El archivo no contiene guías.")
        return [(*key, *result[key]) for key in sorted(result)]
    finally:
        book.close()


def classify(message):
    s = normalize(message)
    if re.search(r"\b(no|sin|pendiente|intento|fallid[oa]|devolucion|remitente|por recoger)\b", s):
        return "Revisar"
    if re.search(r"^(?:envio |paquete )?recogid[oa] (?:por (?:el )?destinatario|en (?:ventanilla|oficina))", s) or s.startswith("entregado en ventanilla"):
        return "Recogido"
    if s == "entrega" or re.match(r"^(?:envio |paquete )?entregad[oa]\b|^entrega realizada\b", s):
        return "Entregado"
    if ("disponible en oficina de correos" in s or "disponible para" in s
            or "en espera de ser recogido" in s or "listo para recoger" in s):
        return "En oficina"
    return "En seguimiento"


def events(html):
    page = BeautifulSoup(html, "html.parser")
    notice = page.select_one("#lblMensaje")
    if notice and "no se encontro informacion" in normalize(notice.text):
        return []
    result = []
    sequence = []
    for tr in page.select("tr"):
        cells = [" ".join(c.stripped_strings) for c in tr.find_all("td", recursive=False)]
        if len(cells) < 3 or not re.match(r"^\d{2}[/.-]\d{2}[/.-]\d{4}", cells[0]):
            continue
        date = cells.pop(0).replace("-", "/").replace(".", "/")
        if re.fullmatch(r"\d\d:\d\d(:\d\d)?", cells[0]):
            date += " " + cells.pop(0)
        if len(cells) < 2 or not cells[1]:
            raise ValueError
        fmt = "%d/%m/%Y" + ["", " %H:%M", " %H:%M:%S"][date.count(":")]
        if len(cells) >= 3 and cells[-1].isdecimal():
            sequence.append(int(cells[-1]))
        result.append((datetime.strptime(date, fmt), cells[0], cells[1]))
    if not result:
        raise ValueError("Respuesta desconocida")
    # Correos numera los movimientos. La hora de origen puede estar en otro huso.
    if len(set(sequence)) == len(result):
        return [event for _, event in sorted(zip(sequence, result))]
    return sorted(result, key=lambda e: e[0])


def lookup(code, year):
    with requests.Session() as session:
        response = session.get(URL, timeout=15)
        response.raise_for_status()
        form = BeautifulSoup(response.content, "html.parser")
        data = {i["name"]: i.get("value", "") for i in form.select("input[type=hidden][name]")}
        if "__VIEWSTATE" not in data or not form.select_one(f'#Periodo option[value="{year}"]'):
            raise ValueError
        data.update(Guia=code, Periodo=str(year), __EVENTTARGET="Busqueda")
        response = session.post(URL, data=data, timeout=20)
        response.raise_for_status()
        return events(response.content)

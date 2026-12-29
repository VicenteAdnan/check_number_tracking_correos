import os
import unittest
from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook
from app import app, db, initialize, process
from tracking import classify, events, spreadsheet

HTML = """<table>
<tr><td>03/05/2026</td><td>10:30</td><td>Puebla</td><td>Entregado en ventanilla</td></tr>
<tr><td>02/05/2026 09:00:00</td><td>CDMX</td><td>En tránsito</td></tr>
</table>"""


class Tests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        os.environ["APP_PASSWORD"] = "test"
        self.auth = dict(auth=("admin", "test"), headers={"X-Tracking": "1"})

    def test_excel(self):
        self.assertEqual(self.client.get("/").status_code, 401)
        self.assertEqual(self.client.post("/guias", auth=("admin", "test")).status_code, 403)
        response = self.client.get("/plantilla.xlsx", **self.auth)
        book = load_workbook(BytesIO(response.data))
        self.assertEqual([c.value for c in book.active[1]], ["Guía", "Año", "Destinatario", "Descripción"])
        book.active["C2"] = "Ana Pérez"
        book.active["D3"] = "Libros"
        for row in (2, 3):
            book.active.cell(row, 1, "001234567")
        buf = BytesIO()
        book.save(buf)
        rows = spreadsheet(buf)
        self.assertEqual([x[0] for x in rows], ["001234567"])
        self.assertEqual(rows[0][2:], ("Ana Pérez", "Libros"))
        book.active.delete_cols(3, 2)
        legacy = BytesIO()
        book.save(legacy)
        self.assertEqual(spreadsheet(legacy)[0][2:], (None, None))

    def test_status(self):
        self.assertEqual(classify("Entregado"), "Entregado")
        self.assertEqual(classify("Entregado en ventanilla"), "Recogido")
        self.assertEqual(classify("Disponible para recoger"), "En oficina")
        self.assertEqual(classify("No entregado"), "Revisar")
        self.assertNotEqual(classify("Entregado al remitente"), "Recogido")

    def test_parse(self):
        self.assertEqual(events(HTML)[-1][1], "Puebla")
        numbered = HTML.replace("ventanilla</td>", "ventanilla</td><td>1</td>").replace(
            "tránsito</td>", "tránsito</td><td>2</td>")
        self.assertEqual(events(numbered)[-1][1], "CDMX")
        self.assertEqual(classify("Entrega"), "Entregado")
        self.assertEqual(classify("Envío disponible en Oficina de Correos."), "En oficina")
        self.assertEqual(events('<span id="lblMensaje">No se encontró información</span>'), [])
        with self.assertRaises(ValueError):
            events("error")

    @unittest.skipUnless(os.getenv("TEST_DB") == "1", "Requiere PostgreSQL de pruebas vacío")
    def test_flow(self):
        initialize()
        for data in ({"recipient": "Ana"}, {"description": "Libros"}, {}):
            self.assertEqual(self.client.post("/guias", data={"code":"ZZ000000000ZZ", **data}, **self.auth).status_code, 200)
        with db() as conn:
            conn.autocommit = True
            with patch("app.lookup", return_value=events(HTML)):
                self.assertTrue(process(conn))
                self.assertFalse(process(conn))
            row = conn.execute("SELECT * FROM packages").fetchone()
            self.assertEqual(row["status"], "Recogido")
            self.client.post(f"/actualizar/{row['id']}", **self.auth)
            with patch("app.lookup", side_effect=ValueError):
                self.assertTrue(process(conn))
            page = self.client.get("/", **self.auth)
            self.assertIn(b"Puebla", page.data)
            self.assertIn(b"Ana", page.data)
            self.assertIn(b"Libros", page.data)
            self.assertIn(b"Error al consultar", page.data)

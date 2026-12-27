"""The History page's "Download as a file"."""

import csv
import html
import io
import json
import re
import tracemalloc
from datetime import timedelta
from unittest import mock

from companion.history import SETTINGS_CHANGED, TAG_DELETED, ActivityLog
from companion.people import SEE, SETTINGS
from companion.web.history_page import as_file
from tests.test_web import NOW
from tests.test_web_people import PeopleWeb


class HistoryFileTests(PeopleWeb):
    def rows(self, b, query=""):
        r = b.get(f"/history/file{query}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["Content-Type"], "text/csv; charset=utf-8")
        self.assertRegex(r.headers["Content-Disposition"], r'^attachment; filename="companion-history-\d{4}-\d\d-\d\d\.csv"$')
        text = r.get_data().decode("utf-8")
        self.assertTrue(text.startswith("\ufeff"))
        return list(csv.DictReader(io.StringIO(text[1:], newline="")))

    def files(self):
        return {p: p.read_bytes() for p in self.data.rglob("*") if p.is_file() and p.suffix in (".json", ".jsonl", ".yml")}

    def test_the_button_keeps_the_filter_and_the_search(self):
        b = self.start()
        self.assertNotIn("/history/file", b.get("/history").text)  # nothing to download yet
        self.snapshot("r1", "Lemon Orzo")
        links = [html.unescape(x) for x in re.findall(r'href="(/history/file[^"]*)"', b.get("/history?kind=ingredients&find=orzo").text)]
        self.assertEqual(links, ["/history/file?kind=ingredients&find=orzo", "/history/file?kind=ingredients&find=orzo&type=json"])
        self.assertEqual([x["Recipe"] for x in self.rows(b, "?kind=ingredients&find=orzo")], ["Lemon Orzo"])

    def test_everything_the_page_holds_and_nothing_is_written(self):
        b = self.start()
        for n in range(70):  # more than one screen
            self.snapshot("r1", "Lemon Orzo", NOW - timedelta(hours=2, minutes=n))
        self.snapshot("r2", "Pot Roast", NOW - timedelta(hours=1), "tags", sent={"tags": [{"name": "Summer"}]},
                      needsLook=[{"text": f"line {n}", "reason": "unclear"} for n in range(7)])
        ActivityLog(self.data).add(TAG_DELETED, now=NOW, name="Coal", reason="junk")
        before, asked = self.files(), len(self.fake.requests)
        rows = self.rows(b)
        self.assertEqual(len(rows), 72)
        self.assertEqual((rows[0]["Recipe"], rows[0]["What"]), ("", "Deleted the unused tag Coal from Mealie (junk)"))  # newest first
        self.assertEqual((rows[1]["Recipe"], rows[1]["What"], rows[1]["Put on"]), ("Pot Roast", "Tagged", "Summer"))
        self.assertIn("line 6 (unclear)", rows[1]["Details"])  # the page stops after five
        self.assertRegex(rows[1]["When"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertEqual(len(self.rows(b, "?kind=tags")), 1)
        self.assertEqual(len(self.rows(b, "?find=orzo")), 70)
        self.assertEqual(len(self.rows(b, "?kind=nonsense")), 72)
        self.assertEqual(self.files(), before)
        self.assertEqual([x for x in self.fake.requests[asked:] if x["method"] != "GET"], [])

    def test_json_has_before_and_after_and_no_secrets(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Stir.")
        answer = b.get("/history/file?type=json")
        self.assertEqual(answer.headers["Content-Type"], "application/json")
        self.assertIn('.json"', answer.headers["Content-Disposition"])
        [row] = json.loads(answer.get_data())
        self.assertEqual((row["recipe"], row["what"]), ("Oat Muffins", "Steps made clearer"))
        [steps] = [p for p in row["before_after"] if p["name"] == "Steps"]
        self.assertEqual([s["text"] for s in steps["new"]], ["Stir."])
        for secret in (self.config.token, "Passw0rd"):
            for url in ("/history/file", "/history/file?type=json"):
                self.assertNotIn(secret, b.get(url).get_data(as_text=True))

    def test_the_size_is_said_and_a_long_history_does_not_fill_the_memory(self):
        b = self.start()
        for find, count in (("nothing has this", 0), ("orzo", 1), ("", 3)):
            for n in {0: [], 1: [0], 3: [1, 2]}[count]:
                self.snapshot(f"r{n}", "Lemon Orzo é", NOW - timedelta(minutes=n), "cleanup",
                              sent={"recipeInstructions": [{"text": f"Stir {n}. " * 50_000}]})
            for form in ("csv", "json"):
                with self.subTest(count=count, form=form):
                    tracemalloc.start()
                    size, pieces = as_file(self.data, form, kind="", find=find, at=str, sees=lambda e: True)
                    held = tracemalloc.get_traced_memory()[0]
                    tracemalloc.stop()
                    data = b"".join(pieces)
                    self.assertEqual(len(data), size)
                    self.assertLess(held, 200_000)  # the three together are over a million bytes
                    answer = b.get(f"/history/file?type={form}&find={find}")
                    self.assertEqual(answer.headers["Content-Length"], str(len(answer.get_data())))
                    if form == "json":
                        self.assertEqual(len(json.loads(data)), count)
                        self.assertEqual(data.decode(), json.dumps(json.loads(data), ensure_ascii=False, indent=1))

    def test_a_fault_is_said_and_gives_no_half_file(self):
        b = self.start()
        self.snapshot("r1", "Lemon Orzo")
        with mock.patch("companion.web.history_page._full_row", side_effect=RuntimeError("broken")), self.assertLogs("companion", "ERROR"):
            answer = b.get("/history/file")
        self.assertEqual(answer.status_code, 500)
        self.assertNotIn("Content-Disposition", answer.headers)

    def test_nothing_in_a_cell_runs_as_a_formula(self):
        b = self.start()
        for n, name in enumerate(("=HYPERLINK(\"http://x\",\"y\")", "+1+1", "-2", "@SUM(A1)", "\tcmd", "\rcmd", "＝1")):
            self.snapshot(f"r{n}", name, NOW - timedelta(minutes=n), "tags", sent={"tags": [{"name": f"=tag{n}"}]})
        rows = self.rows(b)
        self.assertEqual([x["Recipe"][:2] for x in rows], ["'=", "'+", "'-", "'@", "'\t", "'\r", "'＝"])
        self.assertEqual(rows[0]["Put on"], "'=tag0")
        for row in rows:
            for cell in row.values():
                self.assertNotRegex(cell, r"^[=+\-@\t\r\n＝]")

    def test_no_formula_either_where_the_spreadsheet_splits_on_a_semicolon(self):
        b = self.start()
        self.snapshot("r1", "Soup;=1+1; @x;and so on", NOW, "tags", sent={"tags": [{"name": "a"}]})
        self.assertEqual(self.rows(b)[0]["Recipe"], "Soup;'=1+1; '@x;and so on")

    def test_who_may_download_and_what_they_see(self):
        admin = self.start()
        self.snapshot("r1", "Lemon Orzo")
        ActivityLog(self.data).add(SETTINGS_CHANGED, now=NOW, lines=["Dry run: off"], need=SETTINGS)
        self.assertEqual(self.browser().get("/history/file").status_code, 302)  # not signed in
        self.allow()
        self.assertEqual(self.robin.get("/history/file").status_code, 403)
        self.allow(SEE)
        self.assertEqual([x["Recipe"] for x in self.rows(self.robin)], ["Lemon Orzo"])
        for url in ("/history/file?kind=companion", "/history/file?find=dry+run&type=json"):
            self.assertNotIn("Dry run", self.robin.get(url).get_data(as_text=True))
        self.assertEqual(len(self.rows(admin)), 2)
        self.allow(SETTINGS)
        self.assertEqual(len(self.rows(self.robin)), 2)

    def test_a_cell_with_lines_runs_nothing_either(self):
        b = self.start()
        self.snapshot("r1", "Soup;x\n=1+1\r\n@y", NOW, "tags", sent={"tags": [{"name": "a"}]})
        self.assertNotRegex(self.rows(b)[0]["Recipe"], r"[\r\n][=+\-@]")

    def test_one_damaged_change_does_not_hide_the_others(self):
        b = self.start()
        self.snapshot("r1", "Lemon Orzo", NOW - timedelta(hours=1))
        for n, sent in enumerate(({"recipeInstructions": 5}, {"recipeIngredient": ["x"]}, {"notes": 3}, {"recipeServings": "many"})):
            self.snapshot(f"d{n}", f"Damaged {n}", NOW - timedelta(minutes=n), sent=sent)
        rows = self.rows(b)
        self.assertEqual([x["Recipe"] for x in rows], ["Damaged 0", "Damaged 1", "Damaged 2", "Damaged 3", "Lemon Orzo"])
        self.assertTrue(all("its file is damaged" in x["Details"] for x in rows[:4]), rows)
        self.assertEqual(len(json.loads(b.get("/history/file?type=json").get_data())), 5)
        page = b.get("/history")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Lemon Orzo", page.text)
        self.assertEqual(page.text.count("its file is damaged"), 4)

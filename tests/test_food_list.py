"""The food list: which foods are made, his own list, and what an update may not change."""

import tempfile
import unittest
from pathlib import Path

from companion import settings
from companion.config import copy_docker_values, finish_setup, load_config, load_saved, save_changes
from companion.catalog import Catalog
from companion.known_foods import FILE, Food, FoodListStore, KnownFoods, built_in, read_text
from companion.lines import ACCEPTED, REJECTED, Pick, Rules, decide_line, limit_new_foods
from companion.parse_feature import rules_of
from companion.store import write_json
from tests.test_config import BASE
from tests.test_lines import CUP, food, result, text_line


def rules(known=None, **more):
    return Rules(**{"create_foods": True, "only_known": True, "food_names": "lower", "known": known or KnownFoods(), **more})


def decide(name, by=None, foods=(), text=None, note="", **conf):
    text = text or f"2 cups {name}"
    return decide_line(Pick(0, text), text_line(text), result(2, CUP, {"id": None, "name": name}, note=note, **conf), Catalog(foods, [CUP]), by or rules())


class ListTests(unittest.TestCase):
    def test_main_name_for_every_name_on_the_list(self):
        for said, made, note in (("beetroot", "beet", ""), ("Beetroots", "beet", ""), ("beets", "beet", ""), ("chopped kale", "kale", "chopped"),
                                 ("basil leaves", "basil", "leaves"), ("greek yogurt", "Greek yogurt", "")):
            d = decide(said)
            self.assertEqual((d.status, d.create_food, d.line["note"]), (ACCEPTED, made, note), said)
            self.assertEqual((d.line["quantity"], d.line["unit"]["name"], d.line["originalText"]), (2, "cup", f"2 cups {said}"))
            self.assertIn(said.split()[-1], d.fallback_line["note"])  # when Mealie does not take it

    def test_written_as_food_names_says(self):
        self.assertEqual(decide("beetroot", rules(food_names="title")).create_food, "Beet")

    def test_not_on_the_list_stays_in_the_note(self):
        d = decide("zorbles")
        self.assertEqual((d.status, d.create_food, d.line["food"], d.line["note"], d.line["quantity"]), (ACCEPTED, None, None, "zorbles", 2))
        self.assertIn("it is not on the food list", d.no_food)
        self.assertEqual(decide("zorbles", rules(only_known=False)).create_food, "zorbles")  # any food

    def test_mealies_food_under_another_name_is_used(self):
        for name in ("beet", "Beetroot"):
            mine = food(name)
            d = decide("beets" if name == "Beetroot" else "beetroot", foods=[mine])
            self.assertEqual((d.line["food"]["id"], d.create_food, d.no_food), (mine["id"], None, ""))
        self.assertIsNone(decide("beetroot", Rules(known=KnownFoods()), foods=[food("beet")]).line["food"])  # off: as before

    def test_the_checks_stay(self):
        self.assertIsNone(decide("beetroot", food_conf=0.5).create_food)
        self.assertIsNone(decide("beetroot", food_conf=None).create_food)
        self.assertEqual(decide("beetroot", avg=0.5).status, REJECTED)
        ds = [decide(x) for x in ("beetroot", "kale")]
        out = limit_new_foods(ds, Catalog([], [CUP]), rules(foods_per_recipe=1), 0)
        self.assertEqual([d.status for d in out], [ACCEPTED, REJECTED])
        self.assertEqual(decide("beetroot", text="2 cups red beetroot").status, REJECTED)  # "red" would be lost

    def test_his_own_goes_first_and_blocked_is_never_made(self):
        mine = KnownFoods([Food("rocket", ("arugula",)), Food("zorble", ("zorb",))], ["beet", "zorp"])
        self.assertEqual([decide(x, rules(mine)).create_food for x in ("arugula", "zorbs", "beetroot", "kale")], ["rocket", "zorble", None, "kale"])
        self.assertIn("you blocked it", decide("beetroot", rules(mine)).no_food)
        self.assertIsNone(decide("zorps", rules(mine, only_known=False)).create_food)  # any food, but not that one

    def test_built_in_list_is_read_whole(self):
        foods, problems = read_text(Path("companion/known_foods.txt").read_text(encoding="utf-8"))
        self.assertEqual((problems, len(foods)), ([], len(built_in())))
        self.assertGreater(len(foods), 1400)

    def test_a_bad_line_has_its_number(self):
        foods, problems = read_text("# mine\n[Fruit]\nhaskap = honeyberry\n\n= x\nHaskaps\nfig, date\nkiwi = kiwis\nplum = , y\ntay[berry")
        self.assertEqual([(f.name, f.others, f.group) for f in foods], [("haskap", ("honeyberry",), "Fruit")])
        self.assertEqual([p.split(":")[0] for p in problems], [f"Line {n}" for n in (5, 6, 7, 8, 9, 10)])
        self.assertIn("on line 3 already", problems[1])


class OwnFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)

    def config(self, **env):
        return load_config({**BASE, "DATA_DIR": str(self.data), **env})

    def test_saved_and_read(self):
        store = FoodListStore(self.data)
        self.assertEqual(store.load(), KnownFoods())
        store.change(lambda d: d["foods"].append({"name": "zorble", "others": []}))
        self.assertEqual(rules_of(self.config()).known.find("zorbles").name, "zorble")
        self.assertNotEqual(repr(store.load()), repr(KnownFoods()))

    def test_damaged_makes_nothing(self):
        (self.data / FILE).write_text("{")
        for _ in range(2):  # put aside by now, and still nobody knows what was blocked
            r = rules_of(self.config())
            self.assertFalse(r.create_foods)
            self.assertIn("your food list is damaged", decide("beetroot", r).no_food)
        FoodListStore(self.data).change(lambda d: None)
        self.assertTrue(rules_of(self.config()).create_foods)

    # --- new and existing installations ---

    def test_a_new_one_starts_with_the_list(self):
        self.assertEqual(self.config().create_foods, "list")
        copy_docker_values(self.config())
        write_json(self.data / "status.json", {})  # it runs
        self.assertEqual(self.config().create_foods, "list")
        self.assertIn("CREATE_FOODS: list", settings.settings_path(self.data).read_text())

    def test_a_new_one_set_up_on_the_page(self):
        self.assertEqual(finish_setup(self.data, {}, url="http://mealie.test:9925", token="t" * 20, dry_run=True).create_foods, "list")

    def test_an_existing_one_stays_off(self):
        copy_docker_values(self.config())
        path = settings.settings_path(self.data)
        path.write_text("\n".join(x for x in path.read_text().splitlines() if not x.startswith("CREATE_FOODS")) + "\n")  # as an older version left it
        self.assertEqual(load_saved(self.data).create_foods, "off")
        self.assertEqual(save_changes(self.data, {"POLL_SECONDS": 300}).create_foods, "off")
        self.assertIn("CREATE_FOODS: off", path.read_text())

    def test_one_without_settings_files_stays_off(self):
        for sign in ("status.json", "snapshots"):
            with self.subTest(sign), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / sign).mkdir()
                self.assertEqual(load_config({**BASE, "DATA_DIR": tmp}).create_foods, "off")
                self.assertEqual(load_config({**BASE, "DATA_DIR": tmp, "CREATE_FOODS": "list"}).create_foods, "list")

    def test_true_and_false_mean_what_they_did(self):
        for said, want in (("true", "any"), ("ON", "any"), ("1", "any"), ("false", "off"), ("no", "off"), ("off", "off"), ("List", "list"), ("any", "any")):
            self.assertEqual(self.config(CREATE_FOODS=said).create_foods, want)
        copy_docker_values(self.config())
        path = settings.settings_path(self.data)
        for said, want in (("true", "any"), ("false", "off"), ("", "off")):
            path.write_text(path.read_text().replace("CREATE_FOODS: list", f"CREATE_FOODS: {said}"))
            self.assertEqual(load_saved(self.data).create_foods, want)
            path.write_text(path.read_text().replace(f"CREATE_FOODS: {said}", "CREATE_FOODS: list"))
        self.assertEqual(save_changes(self.data, {"CREATE_FOODS": True}).create_foods, "any")


if __name__ == "__main__":
    unittest.main()

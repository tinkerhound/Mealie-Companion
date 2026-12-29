import socket
import time
import unittest
from unittest import mock

from companion import httpclient as h
from companion.mealie import MealieClient
from tests.fake_mealie import TOKEN, FakeMealie


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ClientTestCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.sleeps = []
        self.client = self.make_client()

    def make_client(self, token=TOKEN, url=None, **kw):
        kw.setdefault("timeout", 2)
        return MealieClient(url or self.fake.url, token, sleep=self.sleeps.append, **kw)

    def assertKind(self, kind, fn, *args, **kw):
        with self.assertRaises(h.HttpError) as ctx:
            fn(*args, **kw)
        self.assertEqual(ctx.exception.kind, kind, str(ctx.exception))
        return ctx.exception


class BasicCalls(ClientTestCase):
    def test_about_and_user(self):
        self.assertEqual(self.client.about()["version"], "v3.33.0")
        user = self.client.current_user()
        self.assertFalse(user["admin"])
        self.assertEqual(self.fake.requests[-1]["auth"], f"Bearer {TOKEN}")

    def test_recipe_get_and_patch(self):
        self.fake.add_recipe("Lemonade", ["2 cups water", "1 lemon"])
        r = self.client.get_recipe("lemonade")
        self.assertEqual(len(r["recipeIngredient"]), 2)
        before = r["updatedAt"]
        out = self.client.patch_recipe("lemonade", {"extras": {"a": 1}})
        self.assertEqual(out["extras"], {"a": "1"})  # stored as strings, like Mealie
        self.assertNotEqual(out["updatedAt"], before)
        self.assertEqual(out["recipeIngredient"], r["recipeIngredient"])  # untouched
        self.assertEqual(self.fake.requests[-1]["body"], {"extras": {"a": 1}})

    def test_get_by_id(self):
        r = self.fake.add_recipe("Mocktail")
        self.assertEqual(self.client.get_recipe(r["id"])["slug"], "mocktail")

    def test_empty_patch_refused(self):
        with self.assertRaises(ValueError):
            self.client.patch_recipe("x", {})

    def test_paging_and_created_filter(self):
        stamps = [self.fake.add_recipe(f"Recipe {i}")["createdAt"] for i in range(230)]
        all_ = list(self.client.iter_recipes())
        self.assertEqual(len(all_), 230)
        self.assertEqual(self.fake.count("GET", "/api/recipes"), 3)  # 100 per page
        self.assertNotIn("recipeIngredient", all_[0])  # summaries only
        newer = list(self.client.iter_recipes(created_after=stamps[199]))
        self.assertEqual(len(newer), 30)
        self.assertIn('createdAt+%3E+%22', self.fake.requests[-1]["query"])

    def test_parse(self):
        self.fake.add_unit("cup", "cups")
        self.fake.add_food("flour")
        out = self.client.parse_ingredients(["2 cups flour", "salt to taste"], "nlp")
        self.assertEqual(out[0]["ingredient"]["unit"]["name"], "cup")
        self.assertIn("id", out[0]["ingredient"]["food"])
        self.assertEqual(self.client.parse_ingredients([], "nlp"), [])

    def test_foods_units_tags(self):
        for i in range(150):
            self.fake.add_food(f"food {i}")
        self.fake.add_unit("cup")
        self.assertEqual(len(self.client.list_foods()), 150)
        self.assertEqual(len(self.client.list_units()), 1)
        tag = self.client.create_tag("Needs review")
        self.assertEqual(tag["slug"], "needs-review")
        self.assertEqual([t["name"] for t in self.client.list_tags()], ["Needs review"])
        food = self.client.create_food("lavender")
        self.assertEqual(food["name"], "lavender")


class Errors(ClientTestCase):
    def test_wrong_token_is_auth_and_not_retried(self):
        client = self.make_client(token="wrong-token-123")
        self.assertKind(h.AUTH, client.current_user)
        self.assertEqual(self.fake.count("GET", "/api/users/self"), 1)
        self.assertEqual(self.sleeps, [])

    def test_server_error_retried_then_ok(self):
        self.fake.fail_next("GET", "/api/app/about", 502, times=2)
        self.assertEqual(self.client.about()["version"], "v3.33.0")
        self.assertEqual(self.sleeps, [2.0, 4.0])

    def test_server_error_gives_up(self):
        self.fake.fail_next("GET", "/api/app/about", 500, times=10)
        err = self.assertKind(h.SERVER, self.client.about)
        self.assertEqual(err.status, 500)
        self.assertEqual(self.fake.count("GET", "/api/app/about"), 4)  # 1 + 3 retries

    def test_rate_limit_uses_retry_after(self):
        self.fake.fail_next("GET", "/api/app/about", ("retry_after", 7))
        self.client.about()
        self.assertEqual(self.sleeps, [7.0])

    def test_create_is_never_retried(self):
        self.fake.fail_next("POST", "/api/foods", 503)
        self.assertKind(h.SERVER, self.client.create_food, "basil")
        self.assertEqual(self.fake.count("POST", "/api/foods"), 1)
        self.fake.fail_next("POST", "/api/organizers/tags", "drop")
        self.assertKind(h.NETWORK, self.client.create_tag, "x")
        self.assertEqual(self.fake.count("POST", "/api/organizers/tags"), 1)

    def test_parse_is_retried(self):
        self.fake.fail_next("POST", "/api/parser/ingredients", 500)
        self.client.parse_ingredients(["1 egg"], "nlp")
        self.assertEqual(len(self.sleeps), 1)

    def test_patch_is_only_retried_after_a_look(self):
        self.fake.add_recipe("Coal")
        self.fake.fail_next("PATCH", "/api/recipes/coal", 500)
        self.assertKind(h.SERVER, self.client.patch_recipe, "coal", {"extras": {}})
        self.assertEqual(self.fake.count("PATCH"), 1)
        looks = []
        self.fake.fail_next("PATCH", "/api/recipes/coal", 500)
        self.client.patch_recipe("coal", {"extras": {}}, before_retry=lambda: looks.append(1))
        self.assertEqual((len(looks), self.fake.count("PATCH")), (1, 3))

    def test_timeout(self):
        client = self.make_client(timeout=0.3, retries=0)
        self.fake.fail_next("GET", "/api/app/about", ("delay", 1.0))
        self.assertKind(h.TIMEOUT, client.about)

    def test_connection_refused(self):
        client = self.make_client(url=f"http://127.0.0.1:{free_port()}", retries=1)
        self.assertKind(h.NETWORK, client.about)
        self.assertEqual(len(self.sleeps), 1)

    def test_dropped_connection(self):
        self.fake.fail_next("GET", "/api/users/self", "drop", times=4)
        self.assertKind(h.NETWORK, self.client.current_user)

    def test_redirect_not_followed_and_token_not_sent(self):
        other = FakeMealie().start()
        self.addCleanup(other.stop)
        self.fake.fail_next("GET", "/api/users/self", ("redirect", other.url + "/api/users/self?x=secret"))
        err = self.assertKind(h.REDIRECT, self.client.current_user)
        self.assertEqual(other.requests, [])
        self.assertIn(other.url, str(err))
        self.assertNotIn("secret", str(err))

    def test_forbidden_locked_recipe(self):
        self.fake.add_recipe("Locked", owner="someone-else", locked=True)
        self.assertKind(h.FORBIDDEN, self.client.patch_recipe, "locked", {"extras": {}})
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_not_found(self):
        self.assertKind(h.NOT_FOUND, self.client.get_recipe, "nope")

    def test_422_detail_kept(self):
        self.fake.fail_next("PATCH", "/api/recipes/", 422)
        self.fake.add_recipe("A")
        err = self.assertKind(h.CLIENT, self.client.patch_recipe, "a", {"tags": []})
        self.assertIn("fake error 422", str(err))


class ShapeChecks(ClientTestCase):
    def test_not_json(self):
        self.fake.fail_next("GET", "/api/app/about", ("body", b"<html>proxy error</html>"))
        self.assertKind(h.BAD_RESPONSE, self.client.about)

    def test_missing_keys(self):
        self.fake.fail_next("GET", "/api/users/self", ("body", b'{"id": "x"}'))
        self.assertKind(h.BAD_RESPONSE, self.client.current_user)

    def test_recipe_missing_fields(self):
        self.fake.add_recipe("B")
        self.fake.fail_next("GET", "/api/recipes/b", ("body", b'{"id": "1", "slug": "b"}'))
        self.assertKind(h.BAD_RESPONSE, self.client.get_recipe, "b")

    def test_parser_line_count_mismatch(self):
        self.fake.fail_next("POST", "/api/parser/ingredients", ("body", b"[]"))
        err = self.assertKind(h.BAD_RESPONSE, self.client.parse_ingredients, ["1 egg"], "nlp")
        self.assertIn("sent 1 lines, got 0", str(err))

    def test_the_same_time_reads_the_same_in_the_list_and_in_the_recipe(self):
        """Real Mealie writes "+00:00" in the list and "Z" in the recipe (seen on v3.33.0)."""
        slug = self.fake.add_recipe("Two Spellings", ["1 cup flour"])["slug"]
        raw = self.client.http.request("GET", "/api/recipes", params={"page": 1, "perPage": 50})["items"]
        self.assertTrue(next(r for r in raw if r["slug"] == slug)["updatedAt"].endswith("+00:00"), "the fake is like Mealie")
        listed = next(r for r in self.client.iter_recipes() if r["slug"] == slug)
        self.assertEqual(listed["updatedAt"], self.client.get_recipe(slug)["updatedAt"])

    def test_list_wrong_shape(self):
        self.fake.fail_next("GET", "/api/foods", ("body", b'[{"id": 1}]'))
        self.assertKind(h.BAD_RESPONSE, self.client.list_foods)


class Secrets(ClientTestCase):
    def test_token_not_in_repr_or_errors(self):
        client = self.make_client(token="super-secret-token-xyz", retries=0)
        self.assertNotIn("super-secret", repr(client) + repr(client.http))
        try:
            client.current_user()
        except h.HttpError as exc:
            self.assertNotIn("super-secret", str(exc))


def in_a_hurry(client, *methods, total=1.5, tries=None):
    """Requests with these methods get so little time as a whole; with ``tries`` only the first so many."""
    real, left = client.http._in_time, [tries]

    def in_time(method, *args, **how):
        if method in methods and left[0] != 0:
            how["total"] = total
            left[0] = left[0] and left[0] - 1
        return real(method, *args, **how)
    client.http._in_time = in_time
    return client


class Dripping(ClientTestCase):
    """A server that sends a byte now and then: no single wait is long, but the answer never ends."""

    def test_a_read_ends_and_is_tried_again(self):
        for total in (1.5, 4, 8):  # more when this Mac is so busy that not even the start of the answer came in time: that is another case
            client = in_a_hurry(self.make_client(timeout=total), "GET", total=total, tries=1)  # the next try may take its time
            self.sleeps.clear()
            self.fake.hung_up = 0
            self.fake.fail_next("GET", "/api/app/about", "drip")
            with self.assertLogs("companion", "WARNING") as logs:
                self.assertEqual(client.about()["version"], "v3.33.0")
            if "no answer within" not in logs.output[0]:
                break
        self.assertIn(f"no whole answer within {total:g} s", logs.output[0])
        self.assertEqual(self.sleeps, [2.0])
        self.dripped(1)

    def dripped(self, hung_up):
        """The client hung up. An answer nobody ends goes on for 10 s and is over then, and does not count."""
        for _ in range(300):
            if self.fake.hung_up == hung_up:
                break
            time.sleep(0.05)
        self.assertEqual(self.fake.hung_up, hung_up)

    def test_what_makes_something_is_asked_once(self):
        client = in_a_hurry(self.client, "POST", "PUT", "DELETE")
        self.fake.user["admin"] = True
        self.fake.add_recipe("Cake", ["1 egg"])
        egg, eggs = self.fake.add_food("egg"), self.fake.add_food("eggs")
        for method, path, call in (("POST", "/api/foods", lambda: client.create_food("basil")),
                                   ("POST", "/api/organizers/tags", lambda: client.create_tag("x")),
                                   ("POST", "/api/recipes/cake/duplicate", lambda: client.duplicate_recipe("cake", "Cake 2")),
                                   ("PUT", "/api/foods/merge", lambda: client.merge_items("food", eggs["id"], egg["id"])),
                                   ("DELETE", "/api/recipes/cake", lambda: client.delete_recipe("cake")),
                                   ("POST", "/api/admin/backups", client.create_backup)):
            with self.subTest(path):
                self.fake.fail_next(method, path, "drip")
                exc = self.assertKind(h.TIMEOUT, call)
                self.assertIsNone(exc.status)  # so every caller takes it for "may have been done"
                self.assertEqual(self.fake.count(method, path), 1)
        self.assertEqual(self.sleeps, [])

    def test_files(self):
        self.fake.fail_next("GET", "/api/media", "drip")
        with self.assertRaises(h.HttpError) as ctx:
            self.client.http.download("/api/media/x.webp", limit=100_000, total=1.5)
        self.assertEqual(ctx.exception.kind, h.TIMEOUT)
        self.fake.fail_next("GET", "/api/utils/download", "drip")
        with self.assertRaises(h.HttpError) as ctx:
            self.client.http.fetch("/api/utils/download", lambda answer: answer.read(), params={"token": "secret"}, total=1.5)
        self.assertEqual(ctx.exception.kind, h.TIMEOUT)
        self.assertNotIn("secret", str(ctx.exception))
        self.dripped(2)  # nothing goes on behind it

    def test_how_long(self):
        """Always longer than the longest single wait, so that nothing that is only slow is cut off."""
        client, totals = MealieClient("http://mealie.invalid", TOKEN, retries=0), []

        class Asked(Exception):
            pass

        def join(thread, seconds=None):
            totals.append(seconds)
            raise Asked()

        with mock.patch.object(h.threading.Thread, "start"), mock.patch.object(h.threading.Thread, "join", join):
            for call in (client.about, lambda: client.patch_recipe("a", {"name": "b"}), lambda: client.parse_ingredients(["1 egg"], "openai"),
                         lambda: client.scrape_page("https://example.com"), lambda: client.add_photo("a", "https://example.com/a.jpg"),
                         lambda: client.merge_items("food", "a", "b"), client.create_backup, client.list_foods):
                with self.assertRaises(Asked):
                    call()
        self.assertEqual(totals, [120, 120, 210, 180, 180, 210, 690, 300])


if __name__ == "__main__":
    unittest.main()

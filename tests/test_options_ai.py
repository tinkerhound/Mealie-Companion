"""Every option says whether it needs an AI, and the pages say where something does nothing without one."""

import re
import unittest

from companion.options import AI_BETTER, AI_ONLY, NO_AI, NO_LABEL, OPTIONS
from companion.people import NO_ACCESS, PERMISSIONS, TAGS, person_mark
from tests.test_web import WebTest


class LabelTests(unittest.TestCase):
    def test_every_option_is_labelled_once_or_on_the_short_list(self):
        keys = [k for group in (AI_ONLY, AI_BETTER, NO_AI, NO_LABEL) for k in group]
        self.assertEqual(sorted(keys), sorted(o.key for o in OPTIONS))  # none missing, none twice, no name that is gone
        by_key = {o.key: o for o in OPTIONS}
        self.assertEqual((by_key["CLEANUP"].ai, by_key["STEP_TIMES"].ai, by_key["PARSER"].ai, by_key["AI_MODEL"].ai),
                         ("only", "none", "better", ""))
        self.assertIn("Mealie's AI", by_key["PARSER"].adds)


SETTINGS_LINK = '>Set up the AI</a>'


class PageTests(WebTest):
    def start(self, ai=False, **env):
        self.connected(**({"AI_BASE_URL": "http://127.0.0.1:9/v1", "AI_MODEL": "m", **env} if ai else env))
        return self.signed_in()

    def allow(self, *can):
        """Robin, who may not change settings unless it is in the list."""
        self.signed_in("robin")
        data = self.page.people.load()
        uid = next(u for u, p in data["people"].items() if p["username"] == "robin")
        self.page.people.save_person(uid, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(data, uid))
        return self.signed_in("robin")

    def pills(self, page):
        return re.findall(r'<span class="pill">(AI only|Better with AI|No AI needed)</span>', page)

    def test_the_labels_on_the_settings_pages(self):
        b = self.start(ai=True)
        parsing = b.get("/settings/parsing").text
        self.assertEqual({"AI only", "Better with AI", "No AI needed"}, set(self.pills(parsing)))
        self.assertIn("Mealie&#39;s AI can read the lines", parsing)
        measures = b.get("/settings/measurements").text  # a whole group: said once
        self.assertEqual((measures.count("Nothing here needs an AI."), self.pills(measures)), (1, []))
        self.assertEqual(self.pills(b.get("/settings/ai").text), [])
        self.assertNotIn("Nothing here needs", b.get("/settings/ai").text)

    def test_settings_that_do_nothing_without_an_ai(self):
        b = self.start(AI_FOODS="true", CLEANUP_AUTO="true", STEP_SECTIONS="true")
        said = "This does nothing until an AI is set up."
        for path, times in (("/settings/parsing", 1), ("/settings/clean-up", 2)):
            page = b.get(path).text
            self.assertEqual(page.count(said), times, path)
            self.assertIn("does nothing until one is.", page)
            self.assertIn(SETTINGS_LINK, page)
        self.assertIn("Without an AI, this only works with", b.get("/tags/options").text)

    def test_tag_pages_and_the_button_box(self):
        b = self.start()
        for path, words in (("/tags/options", "No AI is set up: what is marked"), ("/tags/list", "No AI is set up, so no new recipe"),
                            ("/tags/custom", "No AI is set up, so no recipe gets your tags"), ("/settings", "can only archive a recipe")):
            page = b.get(path).text
            self.assertIn(words, page, path)
            self.assertIn(SETTINGS_LINK, page, path)
        own = b.get("/tags/custom").text
        self.assertIn("needs an AI.</span>", own)
        self.assertNotIn('value="try"', own)

    def test_with_an_ai_nothing_of_it_is_said(self):
        b = self.start(ai=True, AI_FOODS="true")
        for path in ("/settings", "/settings/parsing", "/settings/clean-up", "/tags/options", "/tags/list", "/tags/custom"):
            page = b.get(path).text
            for words in (SETTINGS_LINK, "until one is", "until an AI is set up", "needs an AI", "Without an AI", "only archive"):
                self.assertNotIn(words, page, path)

    def test_no_link_for_someone_who_may_not_change_settings(self):
        self.start()
        robin = self.allow(TAGS)
        for path in ("/tags/options", "/tags/list", "/tags/custom"):
            page = robin.get(path).text
            self.assertIn("No AI is set up", page, path)
            self.assertNotIn(SETTINGS_LINK, page, path)

"""bad_import: what a badly imported recipe looks like, its repair, and no word about a good one."""

import copy
import unittest

from companion import bad_import
from companion.bad_import import look, repaired


def line(n, text):
    return {"referenceId": f"r{n}", "note": text, "display": text, "originalText": None, "quantity": 0, "unit": None, "food": None, "title": None,
            "substitutions": [], "referencedRecipe": None}


def recipe(name, lines, steps, description="", links=()):
    steps = [s if isinstance(s, dict) else {"text": s} for s in steps]
    return {"name": name, "description": description, "recipeIngredient": [line(n, x) for n, x in enumerate(lines)],
            "recipeInstructions": [{"id": f"s{n}", "title": "", "summary": "", "ingredientReferences": [{"referenceId": r} for r in dict(links).get(n, ())], **s}
                                   for n, s in enumerate(steps)]}


def twice(text):
    return {"text": text, "summary": text}


BAKE = "Preheat oven to 375. In a deep dish, add coconut milk, pesto, chicken broth and garlic. Stir together. Add ravioli and then gently push them under the sauce. Bake for 25 minutes."
TOP = "Garnish with basil, pine nuts and chives. Serve with asparagus and potatoes."
LINES = ["A can of coconut milk", "3 tbsp of pesto (you can use marinara sauce if you don't like basil)", "1/2 cup chicken broth", "1 tbsp of minced garlic",
         "Basil, pine nuts & chives for garnish"]


def bad(**more):
    return recipe("Frozen cheese ravioli (I got mine at the corner store)", LINES, [twice(BAKE), twice(TOP)], links={0: ["r0", "r1", "r2", "r3"], 1: ["r4"]}, **more)


def notes(r):
    return [x["note"] for x in r["recipeIngredient"]]


def texts(r):
    return [s["text"] for s in r["recipeInstructions"]]


def kinds(r):
    return [c.kind for c in look(r)]


# Good recipes in many styles: name | ingredients | steps. Written before they were tried.
GOOD = """
Chicken Potstickers | 1 lb ground chicken; 2 cups shredded cabbage; 40 dumpling wrappers; 2 tbsp soy sauce | Mix the chicken, cabbage and soy sauce. / Fill the wrappers and seal the edges. / Fry the potstickers for 3 minutes, add water, cover and steam for 5 minutes. / Serve with rice.
Frozen Yogurt Bark | 2 cups Greek yogurt; 1/4 cup honey; 1 cup berries | Mix yogurt and honey. Spread on a lined tray. / Top with berries. Freeze for 3 hours. / Break into pieces.
Frozen Margaritas | 1 cup tequila; 1/2 cup lime juice; 3 cups ice | Blend everything until smooth. / Pour the margaritas into salted glasses.
Leftover Turkey Soup | 3 cups leftover turkey; 8 cups stock; 2 carrots; 1 onion | Simmer the stock, carrots and onion for 20 minutes. / Add the turkey and heat through. Season to taste.
Store-Bought Pizza Dough Garlic Knots | 1 lb pizza dough; 4 tbsp butter; 4 cloves garlic | Preheat the oven to 400°F. / Cut the dough into strips and tie into knots. / Bake for 15 minutes. / Toss with garlic butter.
1 Pound Cake | 1 lb butter; 1 lb sugar; 1 lb flour; 10 eggs | Beat the butter and sugar. Add the eggs one at a time. Fold in the flour. / Bake for 1 hour. / Cool the cake in the pan.
Canned Peaches | 6 lb peaches; 4 cups water; 2 cups sugar | Peel the peaches. / Boil the water and sugar. / Pack the peaches into jars and cover with syrup. Process for 25 minutes.
Salmon and Broccoli | 4 salmon fillets; 1 head broccoli; 2 tbsp olive oil; Salt and pepper to taste | Preheat oven to 425°F. Line a tray with foil. / Toss broccoli with oil. Season with salt and pepper. / Add the salmon. Roast for 12 minutes. / Serve with rice and lemon wedges.
Weeknight Chili | 1 lb ground beef; 1 onion, diced; 2 cans kidney beans; 1 can tomatoes; Sour cream and cheddar, for serving | Brown the beef with the onion. Drain. / Add beans and tomatoes. Simmer for 30 minutes, stirring occasionally. / Serve with sour cream and cheddar.
Banana Bread | 3 ripe bananas; 1/3 cup melted butter; 3/4 cup sugar; 1 egg; 1 1/2 cups flour; 1 tsp baking soda | Preheat the oven to 350°F and grease a loaf pan. / Mash the bananas. Mix in the butter, sugar and egg. / Stir in the baking soda and flour. / Bake for 60 minutes. Cool before slicing.
Croissants | 500 g flour; 300 g butter; 10 g salt; 60 g sugar | Mix the dough and chill it for 1 hour. / Roll out and fold the dough in thirds, then chill for 30 minutes. / Roll out and fold the dough in thirds, then chill for 30 minutes. / Shape and bake at 200°C for 20 minutes.
Overnight Oats | 1/2 cup oats; 1/2 cup milk; 1 tbsp chia seeds | Mix everything in a jar. Refrigerate overnight. Stir and serve.
Scrambled Eggs | 3 eggs; 1 tbsp butter; Salt | Whisk the eggs with a pinch of salt. Melt the butter over low heat. Add the eggs and stir until just set. Serve at once.
Vinaigrette | 3 tbsp olive oil; 1 tbsp vinegar; 1 tsp mustard | Whisk all ingredients together. Season. Use right away.
Pesto Pasta | 1 lb pasta; 1 cup pesto (store-bought is fine); 1/2 cup reserved pasta water; Parmesan, for serving | Cook the pasta in salted water until al dente. Reserve 1/2 cup of the water. Drain. / Toss with pesto and water. / Serve with parmesan.
Beef Stew | 2 lb beef chuck, cubed; 4 carrots, peeled and sliced; 1 lb potatoes; 4 cups beef stock (or vegetable stock); 2 bay leaves | Brown the beef in batches. Set aside. / Add the stock and bay leaves. Return the beef to the pot. Simmer for 1 hour. / Add the carrots and potatoes. Cook for 40 minutes more. Remove the bay leaves. / Serve with crusty bread.
Fish and Chips | 4 cod fillets; 4 potatoes; 1 cup flour; 1 cup beer; Salt and vinegar, to serve | Cut the potatoes into chips. / Whisk the flour and beer. Dip the fish. / Fry the fish for 6 minutes. Drain on paper towels. / Serve with salt and vinegar.
Tikka Masala | 1 lb boneless, skinless chicken thighs; 1 cup yogurt; 2 tbsp garam masala; 1 can tomato puree; 1/2 cup cream | Marinate the chicken in yogurt and garam masala for 1 hour. / Grill the chicken. / Simmer the tomato puree and cream. Add the chicken. / Garnish with cilantro. Serve with rice and naan.
Buttermilk Pancakes | 2 cups flour; 2 cups buttermilk; 2 eggs; 1/4 cup sugar; 2 tsp baking powder; Butter and maple syrup, for serving | Whisk the dry ingredients. / Add buttermilk and eggs. Stir until just combined; do not overmix. / Cook 1/4 cup at a time until bubbles form. Flip. Cook 1 minute more. / Serve warm.
Slow Cooker Pulled Pork | 4 lb pork shoulder; 1 cup barbecue sauce; 1 onion; 8 buns | Place the onion and pork in the slow cooker. / Cook on low for 8 hours. / Shred the pork. Stir in the sauce. / Serve on buns with coleslaw.
Greek Salad | 4 tomatoes; 1 cucumber; 1/2 red onion; 200 g feta; Olive oil, oregano | Chop the tomatoes and cucumber. Slice the onion. / Top with feta. Drizzle with olive oil and sprinkle with oregano.
Guacamole | 3 avocados; 1 lime, juiced; 1/4 cup chopped onion, cilantro and jalapeño; Tortilla chips for serving | Mash the avocados with the lime juice. / Stir in the onion, cilantro and jalapeño. / Serve with chips.
Roast Chicken | 1 whole chicken (4 lb); 2 tbsp butter; 1 lemon; Kosher salt and freshly ground black pepper | Preheat the oven to 425°F. Pat the chicken dry. / Rub with butter. Season inside and out. Put the lemon in the cavity. / Roast for 1 hour 15 minutes. Rest for 15 minutes before carving.
Bolognese | 1 lb ground beef; 1 carrot; 1 celery stalk; 1 onion; 1 can tomatoes; 1 cup milk | Finely chop the vegetables. Cook in oil until soft. / Add the beef. Brown it well. / Pour in the milk. Let it bubble away. / Add the tomatoes. Simmer for 3 hours. / Serve over spaghetti.
Cinnamon Rolls | 3 cups flour; 1 packet yeast; 1 cup milk; 1/2 cup brown sugar; 1 tbsp cinnamon | Knead the dough for 8 minutes. / Let it rise for 1 hour. / Roll out the dough. Spread with butter, sugar and cinnamon. Roll up and cut into 12. / Let them rise for 30 minutes. / Bake for 25 minutes. Ice while warm.
Shakshuka | 2 tbsp olive oil; 1 onion; 1 red pepper; 1 can tomatoes; 6 eggs; Crusty bread, to serve | Cook the onion and pepper. / Add the tomatoes. Simmer for 10 minutes. / Make 6 wells. Crack in the eggs. Cover and cook for 6 minutes. / Garnish with parsley. Serve with bread.
Mac and Cheese | 1 lb macaroni; 4 cups cheddar; 3 cups milk; 1/4 cup butter; 1/4 cup flour | Boil the macaroni. / Melt the butter. Whisk in the flour. Slowly add the milk. / Stir in the cheese. / Mix with the macaroni. Serve.
Brownies | 1 cup butter; 2 cups sugar; 4 eggs; 3/4 cup cocoa powder; 1 cup flour | Preheat the oven to 350°F. Line a 9x13 pan. / Melt the butter. Stir in the sugar and eggs. / Fold in the cocoa and flour. / Bake for 25 minutes. Do not overbake.
Fried Rice | 4 cups cooked rice; 2 eggs; 1 cup frozen peas and carrots; 3 tbsp soy sauce; 2 green onions | Scramble the eggs. Set aside. / Fry the rice for 5 minutes. Add peas, carrots and soy sauce. / Stir in the eggs. Top with green onions.
Tacos | 1 lb ground beef; 1 packet taco seasoning; 8 taco shells; Lettuce and tomato, for topping | Brown the beef. Drain. / Add the seasoning and 2/3 cup water. Simmer for 5 minutes. / Spoon into shells. Top with lettuce and tomato.
Lentil Soup | 1 cup red lentils; 1 onion; 2 carrots; 1 tsp cumin; 6 cups vegetable stock | Soften the onion and carrots in a pot. / Add cumin, lentils and stock. Bring to a boil. Reduce the heat and simmer for 20 minutes. / Blend until smooth. / Serve with yogurt.
Steak | 2 ribeye steaks; 1 tbsp oil; 2 tbsp butter; 3 cloves garlic; 2 sprigs thyme | Bring the steaks to room temperature. Season generously. / Heat the oil until smoking. Careful, it splatters. Sear for 3 minutes per side. / Add butter, garlic and thyme. Baste. / Rest for 10 minutes. Slice against the grain.
Lemonade | 6 lemons; 1 cup sugar; 6 cups water; Ice, for serving | Dissolve the sugar in 1 cup hot water. / Add lemon juice and cold water. Chill. / Serve over ice.
Sheet Pan Sausages | 6 sausages; 1 lb baby potatoes; 2 peppers; 2 tbsp olive oil | Heat oven to 220C/200C fan. / Tip everything into a roasting tin. Season. / Roast for 40 mins, turning halfway. / Serve with a green salad.
Oatmeal Cookies | 1 cup butter; 1 cup brown sugar; 2 eggs; 3 cups oats; 1 1/2 cups flour; 1 cup raisins (you can use chocolate chips, nuts or nothing) | Cream the butter and sugar. / Beat in the eggs. / Stir in the oats, flour and raisins. / Bake at 350°F for 10 minutes.
Ramen Eggs | 6 eggs; 1/2 cup soy sauce; 1/2 cup mirin; 1 cup water | Boil the eggs for 6 1/2 minutes. Cool in ice water. / Peel the eggs. / Soak in the soy sauce, mirin and water for 12 hours.
Caprese | 3 tomatoes; 250 g mozzarella; Fresh basil; Extra virgin olive oil, flaky salt | Slice the tomatoes and mozzarella. / Layer on a plate with basil. / Drizzle with oil. Sprinkle with salt.
Garlic Bread | 1 baguette; 1/2 cup butter; 4 cloves garlic; 2 tbsp parsley | Preheat the oven to 400°F. Mix the butter, garlic and parsley. Spread on the bread. / Bake for 12 minutes.
Iced Coffee | 1 cup strong coffee; 1 tbsp sugar; Milk or cream; Ice | Stir the sugar into the hot coffee. Cool. / Pour over ice. Add milk.
Poached Pears | 4 pears; 1 bottle red wine; 3/4 cup sugar; 1 cinnamon stick | Bring the wine, sugar and cinnamon to a simmer. / Add the pears. Simmer for 25 minutes, turning now and then. / Cool in the syrup. Serve with ice cream.
Pumpkin Pie | 1 can pumpkin puree; 1 can evaporated milk; 2 eggs; 3/4 cup sugar; 1 frozen pie crust | Preheat oven to 425°F. / Whisk the filling. / Pour into the crust. Bake for 15 minutes. / Reduce the heat to 350°F. Bake for 45 minutes. / Cool for 2 hours. Top with whipped cream.
Kale Chips | 1 bunch kale; 1 tbsp olive oil; 1/2 tsp salt | Preheat the oven to 300°F. / Tear the kale. Toss with oil and salt. / Bake for 20 minutes.
Vegetable Curry | 1 tbsp oil; 1 onion; 2 tbsp curry powder; 1 can coconut milk; 4 cups mixed vegetables; 1 can chickpeas | Fry the onion. Add curry powder. Cook for 1 minute. / Add coconut milk, vegetables and chickpeas. Simmer for 15 minutes. / Serve with rice.
Frozen Pea Soup | 1 lb frozen peas; 1 onion; 3 cups stock; Mint | Soften the onion. / Add the peas and stock. Boil for 3 minutes. / Blend with mint.
Hot Dogs | 8 hot dogs; 8 buns; Ketchup, mustard and relish | Grill the hot dogs. / Put them in buns. / Top with ketchup, mustard and relish.
""".strip().split("\n")


def good():
    for row in GOOD:
        name, lines, steps = (x.strip() for x in row.split(" | "))
        yield recipe(name, lines.split("; "), steps.split(" / "))


class GoodRecipes(unittest.TestCase):
    def test_a_good_recipe_gives_nothing(self):
        self.assertGreaterEqual(len(GOOD), 40)
        for r in good():
            with self.subTest(r["name"]):
                found = look(r)
                self.assertTrue(not found or bad_import.only_garnish(c.kind for c in found))
                self.assertEqual([c.before for c in found], {"Weeknight Chili": ["Sour cream and cheddar, for serving"], "Buttermilk Pancakes": ["Butter and maple syrup, for serving"], "Tacos": ["Lettuce and tomato, for topping"]}.get(r["name"], []))

    def test_nothing_to_look_at(self):
        for r in ({}, {"name": "Soup"}, recipe("Soup", [], []), recipe("Soup", ["1 onion"], [{"text": None}])):
            self.assertEqual(look(r), [])


class TheWholeCase(unittest.TestCase):
    def test_all_of_it(self):
        before = bad()
        kept = copy.deepcopy(before)
        new = repaired(before, foods={"marinara sauce": {"id": "f9", "name": "Marinara sauce"}})
        self.assertEqual(before, kept)
        self.assertEqual(notes(new), ["Frozen cheese ravioli (I got mine at the corner store)", "A can of coconut milk", "3 tbsp of pesto", "1/2 cup chicken broth",
                                      "1 tbsp of minced garlic", "Basil for garnish", "pine nuts for garnish", "chives for garnish"])
        self.assertEqual(new["recipeIngredient"][2]["substitutions"], [{"substituteFoodId": "f9", "note": "if you don't like basil"}])
        self.assertEqual(texts(new), ["Preheat oven to 375.", "In a deep dish, add coconut milk, pesto, chicken broth and garlic. Stir together.",
                                      "Add ravioli and then gently push them under the sauce.", "Bake for 25 minutes.", "Garnish with basil, pine nuts and chives.",
                                      "Serve with asparagus and potatoes."])
        self.assertFalse(any(s["summary"] or s["title"] for s in new["recipeInstructions"]))
        self.assertIn("asparagus and potatoes", new["description"])
        self.assertEqual(new["name"], "Cheese Ravioli with Coconut Milk and Pesto")
        self.assertEqual(look(new), [])

    def test_links_and_ids(self):
        new = repaired(bad())
        refs = [x["referenceId"] for x in new["recipeIngredient"]]
        self.assertEqual(len(set(refs)), 8)
        self.assertEqual(refs[1:6], ["r0", "r1", "r2", "r3", "r4"])
        links = [[x["referenceId"] for x in s["ingredientReferences"]] for s in new["recipeInstructions"]]
        self.assertEqual(links, [[], ["r0", "r1", "r2", "r3"], [], [], refs[5:], []])
        self.assertEqual([s.get("id") for s in new["recipeInstructions"]], ["s0", None, None, None, "s1", None])

    def test_each_change_can_be_left_out(self):
        r = bad()
        keys = [c.key for c in look(r)]
        for c in look(r):
            if c.kind != bad_import.SUBSTITUTE:
                new = repaired(r, [c.key, *filter(None, [c.needs])])
                self.assertNotEqual(new, r)
                self.assertEqual(notes(new) != notes(r), c.kind in ("lost", "title", "split-line"))
        self.assertEqual(repaired(r, []), r)
        self.assertEqual(len(keys), len(set(keys)))

    def test_again_offers_what_was_left_out(self):
        """After a part of it there is no strong sign any more. ``again`` knows that it was a bad import."""
        r, foods = bad(), {"marinara sauce": {"id": "f9", "name": "Marinara sauce"}}
        every = [c.key for c in look(r)]
        whole = repaired(r, foods=foods)
        self.assertEqual(look(whole, again=True), [])
        for left in every:
            first = [c.key for c in look(r) if left not in (c.key, c.needs)]
            with self.subTest(left):
                new = repaired(r, first, foods=foods)
                rest = look(new, again=True)
                self.assertTrue(rest)
                done = repaired(new, [c.key for c in rest], foods=foods, again=True)
                self.assertEqual(look(done, again=True), [])
                self.assertEqual((done["name"], sorted(notes(done)), texts(done), done["description"]), (whole["name"], sorted(notes(whole)), texts(whole), whole["description"]))
        self.assertEqual(look(repaired(r, ["lost"])), [c for c in look(repaired(r, ["lost"])) if c.kind != "title"])  # not by itself
        for good_one in good():
            self.assertNotIn("title", [c.kind for c in look(good_one, again=True)])

    def test_refusals(self):
        r = bad()
        for keys, says in ((["split-step 9"], "changed since"), (["split-step 2"], "only works together"), (["split-step 1"], "only works together"), (["substitute 2"], "does not have the food")):
            with self.subTest(keys), self.assertRaisesRegex(ValueError, says):
                repaired(r, keys)
        with self.assertRaisesRegex(ValueError, "does not have the food"):  # another food than the line says
            repaired(r, ["substitute 2"], foods={"marinara sauce": {"id": "f1", "name": "Butter"}})


class LostFood(unittest.TestCase):
    STEPS = ["Heat the oil in a pan.", "Add the shrimp and cook for 3 minutes.", "Serve."]

    def test_back_as_the_first_line(self):
        for title in ("1 lb shrimp", "A bag of frozen shrimp", "Frozen shrimp", "Shrimp (I used the big ones)", "2 cups cooked shrimp, thawed"):
            with self.subTest(title):
                r = recipe(title, ["2 tbsp oil", "1 tsp salt"], self.STEPS)
                self.assertEqual(kinds(r), ["lost", "title"])
                self.assertEqual(look(r)[1].after, ())  # nothing says what the dish is: a person has to
                self.assertEqual(notes(repaired(r)), [title, "2 tbsp oil", "1 tsp salt"])
                self.assertEqual(repaired(r)["name"], title)
                self.assertEqual(repaired(r, title=" Garlic  Shrimp ")["name"], "Garlic Shrimp")
                with self.assertRaisesRegex(ValueError, "needs a title"):
                    repaired(r, ["lost", "title"])

    def test_more_foods(self):
        for title, step in (
                ("2 chicken breasts", "Add the chicken breasts and cook for 6 minutes."), ("2 chicken breasts", "Season the chicken and sear for 6 minutes."),
                ("2 large chicken breasts, sliced", "Cook the chicken."), ("4 salmon fillets", "Place the salmon on a tray."), ("3 pork chops", "Sear the pork chops."),
                ("A block of feta (I got mine at the market)", "Place the feta in a dish."), ("1 block feta", "Crumble the feta on top."),
                ("1 pack of gnocchi", "Tip the gnocchi into the dish."), ("Shelf-stable gnocchi", "Add the gnocchi."),
                ("1 sheet puff pastry", "Lay the puff pastry on a tray."), ("Frozen puff pastry", "Roll out the puff pastry and lay it on a tray."),
                ("Frozen puff pastry (any brand)", "Unroll the puff pastry. Top with the tomatoes.")):
            with self.subTest(title, step=step):
                r = recipe(title, ["2 tbsp oil", "1 cup cherry tomatoes"], ["Heat the oven.", step, "Serve."])
                self.assertEqual(kinds(r)[:2], ["lost", "title"])
                self.assertEqual(notes(repaired(r))[0], title)

    def test_made_here_or_on_the_list(self):
        oil = ["2 tbsp oil"]
        for title, lines, steps in (
                ("24 meatballs", ["1 lb beef"], ["Mix.", "Place the meatballs on a tray."]), ("12 dinner rolls", ["3 cups flour"], ["Place the rolls on a tray."]),
                ("12 bagels", ["3 cups flour"], ["Boil the bagels."]), ("2 pizzas", ["3 cups flour"], ["Place the pizzas in the oven."]),
                ("6 eggs", oil, ["Boil the eggs."]), ("30 minute chicken", oil, ["Add the chicken."]), ("5 spice chicken breasts", ["2 tsp spice"], ["Cook the chicken."]),
                ("2 chicken breasts", ["1 lb chicken breast"], ["Cook the chicken breasts."]), ("2 chicken breasts", ["1 lb chicken, sliced"], ["Season the chicken."]),
                ("2 chicken breasts", ["1 cup chicken stock"], ["Add the chicken stock."]), ("2 chicken breasts", oil, ["Heat the oil."]),
                ("Chicken breasts", oil, ["Cook the chicken breasts."]), ("4 cauliflower steaks", oil, ["Sear the steaks."]),
                ("Frozen puff pastry", ["2 cups flour", "1 cup butter"], ["Roll out the puff pastry."]), ("1 lb pizza dough", ["3 cups flour"], ["Cut the pizza dough in two."]),
                ("1 lb pizza dough", ["3 cups semolina"], ["Knead it well.", "Roll out the pizza dough."]), ("1 block feta", ["200 g feta"], ["Add the feta."])):
            with self.subTest(title, lines=lines):
                self.assertEqual(look(recipe(title, lines, steps)), [])

    def test_a_bracket_about_the_dish(self):
        lines, steps = ["1 can chickpeas", "2 tbsp tahini", "1 lemon"], ["Blend the chickpeas, tahini and lemon until smooth.", "Season the hummus with salt and serve."]
        for said in ("better than store-bought", "I use canned chickpeas", "I like it better than store bought", "no need for store-bought", "I got this from my aunt", "I used a food processor",
                     "any brand of tahini works", "we found it in an old cookbook", "I buy the tahini at the store"):
            for last in (steps[1], "Add the hummus to a plate.", "Stir in salt and season the hummus.", "Add the hummus and some bread."):
                with self.subTest(said, last=last):
                    self.assertEqual(look(recipe(f"Hummus ({said})", lines, [steps[0], last])), [])
        for said in ("store-bought is fine", "I used the canned kind"):  # could be of the dish too, and it is made here
            self.assertEqual(look(recipe(f"Hummus ({said})", lines, steps)), [], said)
        for said in ("I got mine at the corner store", "we bought them at the market", "any brand", "store-bought", "from the store", "I used the big ones"):
            self.assertEqual(kinds(recipe(f"Shrimp ({said})", ["2 tbsp oil"], self.STEPS)), ["lost", "title"], said)

    def test_canned_or_frozen_here(self):
        tomato = ["5 lb tomatoes", "1 onion"]
        for title, lines, steps in (
                ("Canned Tomato Sauce", tomato, ["Cook the tomatoes and onion down.", "Season the sauce and ladle into jars."]),
                ("Canned Tomato Sauce", tomato, ["Cook the tomatoes and onion down.", "Season the sauce."]),
                ("Canned Tomato Sauce", tomato, ["Cook the tomatoes and onion down.", "Add salt to the sauce."]),
                ("Canned Tomato Sauce", tomato, ["Cook the tomatoes and onion down.", "Add the sauce to hot jars."]),
                ("Canned Salsa", tomato, ["Chop the tomatoes and onion.", "Boil the salsa for 10 minutes."]),
                ("Canned Applesauce", ["4 lb apples"], ["Boil the apples until soft.", "Put the applesauce in jars."]),
                ("Frozen Pesto", ["2 cups basil", "1/2 cup oil"], ["Blend the basil and oil.", "Place the pesto in an ice cube tray."]),
                ("Frozen Meatballs", ["1 lb beef", "1 egg"], ["Combine the beef and egg.", "Place the meatballs on a tray."]),
                ("Leftover Tomato Sauce", ["3 tomatoes", "1 onion"], ["Simmer the tomatoes and onion.", "Season the sauce."]),
                ("1 jar salsa", tomato, ["Chop the tomatoes and onion.", "Season the salsa."])):
            with self.subTest(title, steps=steps):
                self.assertEqual(look(recipe(title, lines, steps)), [])
        for title, steps in (("Canned chickpeas", ["Fry the onion.", "Add the chickpeas."]), ("Leftover turkey", ["Fry the onion.", "Place the turkey on top."]),
                             ("Frozen gnocchi", ["Fry the onion.", "Stir in the gnocchi."]), ("Frozen gnocchi", ["Boil the gnocchi.", "Fry the onion."])):
            with self.subTest(title, steps=steps):
                self.assertEqual(kinds(recipe(title, ["1 onion"], steps)), ["lost", "title"])

    def test_prepared_before_it_is_used(self):
        for title, lines, steps in (
                ("1 block tofu", ["2 tbsp soy sauce", "1 tbsp oil"], ["Press the tofu and cut into cubes.", "Add the tofu to a hot pan with the oil and fry.", "Add the soy sauce."]),
                ("2 chicken breasts", ["1 tbsp oil"], ["Pat dry the chicken breasts.", "Cook the chicken."]),
                ("2 lbs chicken thighs", ["3 tbsp soy sauce", "2 tbsp honey"], ["To make the marinade, whisk soy sauce and honey.", "Add the chicken thighs and bake."])):
            with self.subTest(title):
                self.assertEqual(kinds(recipe(title, lines, steps)), ["lost", "title"])
        for title, lines, steps in (
                ("1 block tofu", ["4 cups soy milk", "1 tsp nigari"], ["Heat the soy milk and nigari.", "Press the tofu.", "Place the tofu in water."]),
                ("1 lb meatballs", ["1 lb beef", "1 can tomatoes"], ["Mix the beef.", "Make the sauce.", "Add the meatballs."])):
            with self.subTest(title, made=True):
                self.assertEqual(look(recipe(title, lines, steps)), [])

    def test_not_an_ingredient(self):
        for title, lines, steps in (
                ("Shrimp", ["2 tbsp oil"], self.STEPS), ("Garlic Shrimp", ["2 tbsp oil"], self.STEPS),
                ("1 lb shrimp", ["1 lb prawns, or shrimp"], self.STEPS), ("Frozen shrimp", ["2 tbsp oil"], ["Heat the oil.", "Serve."]),
                ("Frozen shrimp with rice", ["2 tbsp oil"], self.STEPS),
                ("Frozen dumplings", ["1 lb pork", "40 wrappers"], ["Fill the wrappers and seal.", "Fry the dumplings."]),
                ("5 Ingredient Shrimp", ["2 tbsp oil"], self.STEPS)):
            with self.subTest(title, lines=lines):
                self.assertEqual(look(recipe(title, lines, steps)), [])


class Steps(unittest.TestCase):
    def test_doubled_name(self):
        r = recipe("Soup", ["1 onion"], [twice("Chop the onion and fry it."), {"text": "Bake.", "summary": "Bake"}])
        self.assertEqual(kinds(r), ["doubled"])
        self.assertEqual([s["summary"] for s in repaired(r)["recipeInstructions"]], ["", "Bake"])

    def test_same_step_twice(self):
        text = "Add the onion and cook until it is soft."
        r = recipe("Soup", ["1 onion"], [text, text, "Serve."], links={1: ["r0"]})
        self.assertEqual(kinds(r), ["twice"])
        new = repaired(r)
        self.assertEqual(texts(new), [text, "Serve."])
        self.assertEqual(new["recipeInstructions"][0]["ingredientReferences"], [{"referenceId": "r0"}])
        for steps in ([text, "Stir.", text], ["Bake.", "Bake."], ["Brush the dough with butter and leave it."] * 2, ["Fold the dough over and rest for 30 minutes."] * 2):
            self.assertEqual(look(recipe("Soup", ["1 onion"], steps)), [], steps)

    def test_one_of_several_is_added_again(self):
        for text in ("Add one egg and beat well until fully combined.", "Add an egg and mix until fully combined.", "Add 1 egg and mix until fully combined.", "Add another egg and mix until combined.",
                     "Pour in half of the milk and mix well.", "Add a third of the flour and mix well.", "Add 1/2 cup flour and mix until smooth.", "Mix in ½ cup flour until it is smooth.",
                     "Fry a batch of fritters until golden brown.", "Add each egg and mix until fully combined.", "Ladle a scoop of batter into the pan."):
            r = recipe("Custard", ["2 eggs", "1 cup milk"], [text, text, "Bake."])
            self.assertEqual(look(r), [], text)
            self.assertEqual(repaired(r), r)

    def test_the_whole_method_in_one_step(self):
        text = "Preheat the oven to 350°F. Whisk the eggs and milk in a bowl. Season with salt. Pour into a dish. Bake for 30 minutes, until set. Do not let it brown. Serve warm with toast."
        r = recipe("Egg Bake", ["6 eggs", "1 cup milk"], [text])
        self.assertEqual(kinds(r), ["split-step"])
        self.assertEqual(texts(repaired(r)), ["Preheat the oven to 350°F.", "Whisk the eggs and milk in a bowl. Season with salt.", "Pour into a dish.",
                                              "Bake for 30 minutes, until set. Do not let it brown.", "Serve warm with toast."])

    def parts(self, text):
        return [words for _, words in bad_import._parts(text)]

    def test_what_stays_together(self):
        for text, wanted in (
                ("Heat the oil in a pan. Be careful, it splatters. Add the chicken. Cook it for 5 minutes.", ["Heat the oil in a pan. Be careful, it splatters.", "Add the chicken. Cook it for 5 minutes."]),
                ("Preheat oven to 425. Toss everything on a tray.", ["Preheat oven to 425.", "Toss everything on a tray."]),
                ("Careful, the pan is hot. Add the onions to the pan.", ["Careful, the pan is hot. Add the onions to the pan."]),
                ("Bake the bread for 1 hour. Turn the pan halfway. Then cool the bread on a rack for an hour.", ["Bake the bread for 1 hour. Turn the pan halfway.", "Then cool the bread on a rack for an hour."]),
                ("Mix flour and 1 tsp. salt in a bowl. Bake 20 min. at 350 degrees.", ["Mix flour and 1 tsp. salt in a bowl.", "Bake 20 min. at 350 degrees."]),
                ("Simmer the sauce until thick; stir it often. Add the pasta to the sauce.", ["Simmer the sauce until thick; stir it often.", "Add the pasta to the sauce."])):
            with self.subTest(text):
                self.assertEqual(self.parts(text), wanted)

    def test_no_split(self):
        one = BAKE.replace("Bake", "Then bake")
        for step in ({**twice(one), "durationSeconds": 1500}, twice(one.replace("Add ravioli", "**Add** ravioli")), twice("1. " + one)):
            self.assertNotIn("split-step", kinds(recipe("Ravioli Bake", ["1 bag ravioli"], [step])))
        # a link that no new step surely has: the step stays whole
        self.assertNotIn("split-step", kinds(recipe("Ravioli Bake", ["1 bag ravioli", "1 cup zucchini"], [twice(BAKE)], links={0: ["r1"]})))


class Lines(unittest.TestCase):
    def test_the_line_and_its_step_both_split(self):
        """The step says "cilantro", the new line "cilantro for topping"."""
        for what in ("for topping", "for garnish", "to serve", "for serving"):
            with self.subTest(what=what):
                r = recipe("4 salmon fillets", [f"cilantro, lime and avocado {what}"], ["Add the salmon to the pan. Top with cilantro, lime and avocado."], links={0: ["r0"]})
                changes = look(r)
                self.assertLessEqual({"split-line", "split-step"}, {c.kind for c in changes})
                new = repaired(r, [c.key for c in changes], title="A Dish")
                refs = [x["referenceId"] for x in new["recipeIngredient"] if x["note"].endswith(what)]
                self.assertEqual(len(refs), 3)
                self.assertEqual([[x["referenceId"] for x in s["ingredientReferences"]] for s in new["recipeInstructions"]], [[], refs])
        # a link that was wrong already, to a step with none of these foods: refused, and it says what helps
        r = recipe("1 block tofu", ["Chili crisp, green onions & sesame seeds for garnish"],
                   ["Add the tofu to the pan. Sprinkle with salt, pepper and paprika. Bake for 20 minutes."], links={0: ["r0"]})
        keys = [c.key for c in look(r)]
        with self.assertRaisesRegex(ValueError, "Take off the tick"):
            repaired(r, keys, title="A Dish")
        for kind in ("split-line", "split-step"):
            repaired(r, [k for k in keys if not k.startswith(kind)], title="A Dish")

    def split(self, text):
        return bad_import._foods_in(text, bad_import.KnownFoods())

    def test_several_foods(self):
        self.assertEqual(self.split("Sour cream, salsa and cilantro, for serving"), ["Sour cream, for serving", "salsa, for serving", "cilantro, for serving"])
        self.assertEqual(self.split("Salsa and sour cream for topping"), ["Salsa for topping", "sour cream for topping"])
        self.assertEqual(self.split("Cilantro and salsa for serving"), ["Cilantro for serving", "salsa for serving"])
        self.assertEqual(self.split("Lettuce, tomato & cheddar for topping"), ["Lettuce for topping", "tomato for topping", "cheddar for topping"])
        self.assertEqual(self.split("cheddar and cheddar cheese for topping"), [])  # the same food

    def test_stays_one_line(self):
        for text in ("salt and vinegar chips", "boneless, skinless chicken", "2 cups basil, mint and parsley", "a handful of basil, mint and parsley", "chopped basil, mint and parsley",
                     "half and half", "macaroni and cheese for serving", "basil, mint or parsley", "salt, onion and garlic powder", "chicken, beef and vegetable stock",
                     "basil, mint, whatever you like", "basil, basil and mint", "Basil (fresh), mint and parsley", "green, red and yellow bell pepper"):
            with self.subTest(text):
                self.assertEqual(self.split(text), [])

    def test_section_title_and_a_parsed_line(self):
        r = recipe("Tacos", ["Sour cream, salsa and cilantro for serving"], [twice("Fry the onion in a pan until it is soft and golden.")])
        r["recipeIngredient"][0]["title"] = "Toppings"
        self.assertEqual([x["title"] for x in repaired(r)["recipeIngredient"]], ["Toppings", None, None])
        r["recipeIngredient"][0]["food"] = {"id": "f1", "name": "sour cream"}
        self.assertEqual(kinds(r), ["doubled"])

    def test_in_a_recipe_that_looks_good(self):
        """Only a line with what goes on top, and nothing else."""
        r = recipe("Tacos", ["Sour cream, salsa and cilantro for serving", "1 lb beef (you can use lamb if you like it stronger)", "Basil, mint and parsley", "Butter and flour for the pan"],
                   ["Fry the beef.", "Top with sour cream, salsa and cilantro. Serve with rice."], links={0: ["r1"], 1: ["r0"]})
        self.assertEqual([c.key for c in look(r)], ["split-line 1"])
        new = repaired(r)
        self.assertEqual(notes(new), ["Sour cream for serving", "salsa for serving", "cilantro for serving", *notes(r)[1:]])
        self.assertEqual((texts(new), new["name"], new["description"]), (texts(r), r["name"], r["description"]))
        refs = [x["referenceId"] for x in new["recipeIngredient"]]
        self.assertEqual([[x["referenceId"] for x in s["ingredientReferences"]] for s in new["recipeInstructions"]], [["r1"], refs[:3]])
        self.assertEqual(look(new), [])
        for text in ("Salt and pepper to taste", "Butter and flour for the pan", "Basil and mint", "macaroni and cheese for serving", "2 tbsp basil and mint for garnish", "basil or mint for garnish"):
            with self.subTest(text):
                self.assertEqual(look(recipe("Tacos", [text, "1 lb beef"], ["Fry the beef.", "Serve."])), [])


class Substitutes(unittest.TestCase):
    def of(self, text):
        return [c.after for c in look(recipe("Soup", [text], [twice("Fry the onion in a pan until it is soft and golden.")])) if c.kind == "substitute"]

    def test_found(self):
        self.assertEqual(self.of("1 cup cream (you can also use coconut milk instead)"), [("coconut milk", "")])
        self.assertEqual(self.of("1 lb beef (use lamb if you like it stronger)"), [("lamb", "if you like it stronger")])

    def test_not_certain(self):
        for text in ("1 cup cream (or use coconut milk)", "1 cup cream (you can use less if you like)", "1 cup cream (you can use 2 cups milk)", "1 cup cream (you can use milk and butter)",
                     "1 lb beef (you can use frozen)", "1 cup cream (you can use coconut milk) and butter", "2 tbsp curry paste (you can use curry paste if you have it)"):
            with self.subTest(text):
                self.assertEqual(self.of(text), [])


class Beside(unittest.TestCase):
    def of(self, last, lines=("1 onion",), **more):
        return [c.after[0] for c in look(recipe("Stew", list(lines), [twice("Fry the onion in a pan until it is soft and golden."), last], **more)) if c.kind == "beside"]

    def test_said_in_the_description(self):
        [said] = self.of("Serve over steamed rice.", description="My own.")
        self.assertIn("steamed rice", said)
        r = recipe("Stew", ["1 onion"], [twice("Fry the onion in a pan until it is soft and golden."), "Serve over rice."], description="My own.")
        self.assertEqual(repaired(r)["description"], "My own.\n\nServed with rice: not in the ingredients, so make that before the recipe is finished.")

    def test_nothing_to_make(self):
        for last in ("Serve with a wedge of lemon.", "Serve with extra sauce.", "Serve over ice.", "Serve with rice or pasta.", "Serve with rice if you like.", "Serve hot."):
            self.assertEqual(self.of(last), [], last)
        self.assertEqual(self.of("Serve with rice.", ["2 cups rice"]), [])
        self.assertEqual(self.of("Serve with rice.", description="With rice."), [])
        self.assertEqual(self.of("Cook the rice. Serve with rice."), [])


class Safety(unittest.TestCase):
    def test_a_repair_that_loses_something_is_dropped(self):
        real = bad_import._parts
        try:
            bad_import._parts = lambda text: [(a, b.replace("375", "35").replace("Garnish", "Top")) for a, b in real(text)]
            self.assertNotIn("split-step", kinds(bad()))
        finally:
            bad_import._parts = real
        real = bad_import._foods_in
        try:
            bad_import._foods_in = lambda *a: real(*a)[:2]
            self.assertNotIn("split-line", kinds(bad()))
        finally:
            bad_import._foods_in = real


if __name__ == "__main__":
    unittest.main()

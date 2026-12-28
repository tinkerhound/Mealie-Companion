"""Made-up steps to measure "leave clear steps alone" with, written before the code that judges them. The code is never fitted to one of them by its words."""

CLEAR = """Preheat the oven to 350°F.
Season with salt and pepper.
In a large bowl, whisk together the flour, sugar and salt.
Meanwhile, bring a large pot of salted water to a boil.
Once hot, add the onions and cook until soft, about 5 minutes.
Bake for 25 to 30 minutes, until golden brown.
Drain the pasta, reserving 1 cup of the cooking water.
Remove from the heat and let it rest for 10 minutes.
Stir in the cheese until melted.
Cover and refrigerate for at least 2 hours.
Add the garlic and cook for 1 minute. Do not let it burn.
Line a baking sheet with parchment paper.
Using a slotted spoon, transfer the bacon to a plate lined with paper towels.
When the butter foams, add the sage leaves.
Gently fold in the blueberries.
Heat 2 tablespoons of oil in a skillet over medium-high heat.
Pour the batter into the prepared pan and smooth the top.
Serve warm with whipped cream.
Reduce the heat to low and simmer for 20 minutes, stirring now and then.
To serve, divide the rice between four bowls and top with the salmon.
Rub the chicken all over with the spice mix.
After 10 minutes, turn the potatoes.
Beat the butter and sugar with a mixer until light and fluffy, 3 to 4 minutes.
Slice the steak against the grain.
Return the beef to the pot. Add the broth, tomatoes and bay leaf.
Let the dough rise in a warm place until doubled in size, about 1 hour.
Do not overmix.
If the sauce is too thick, add a splash of water.
Roll the dough into 1-inch balls and place them 2 inches apart on the baking sheet.
Flip the pancakes when bubbles form on top.
While the soup simmers, toast the bread.
Marinate the tofu for 30 minutes.
Combine the lime juice, fish sauce and brown sugar in a small bowl.
Cool completely on a wire rack before slicing.
Garnish with parsley.
For the dressing, whisk the olive oil, vinegar and mustard.
Crack the eggs into the wells, cover the pan and cook until the whites are set.
Carefully lower the eggs into the boiling water. Cook for 7 minutes.
Mash the avocado with a fork and season with lime juice and salt.
Taste and adjust the seasoning.""".split("\n")

MESSY = """So now you want to go ahead and preheat your oven to 350°F.
dont forget to grease the pan really well
PREHEAT OVEN TO 400 AND LINE A TRAY
Basically you just mix everything together in a bowl until it looks good.
Add the onions and cook them and then add the garlic and cook that and then add the tomatoes and let it all simmer for a while and stir it.
You're gonna want to let this sit for about 10 minutes.
add flour, sugar, salt mix well
After that add the carrots, which you have peeled and chopped before.
Mix the eggs with the milk.Pour over the bread.Let it soak.
Now what I like to do is take the chicken out of the fridge and let it come up to temperature on the counter.
The oven should be at 375°F by now.
Then you will need to put the potatoes, that should already have been boiled, in the pan with the butter.
Bake 20 min @ 180
Stir stir stir!!!
Cook the pasta according to the package drain it and put it back in the pot
OK so the next thing is the sauce, and this is the fun part.
My grandmother always used to add a bit of nutmeg here, but it is up to you.
Whisk the eggs, add the sugar, beat in the butter, fold in the flour, pour in the milk, add the vanilla and stir in the chocolate chips.
Its best to use a big bowl for this.
Melt butter. Add flour. Stir. Add milk. Stir. Add cheese. Stir. Add pasta. Bake.
Go ahead and pour the sauce over the noodles.
Make sure that you remember to turn the heat down before you put the lid on, because otherwise it will boil over and you will have a big mess to clean.
Simmer the soup for 30 minutes, then blend it until it is smooth and return it to the pot, after which you can add the cream and heat it through without letting it boil.
Put the cake in the oven and bake it for 40 minutes and check it with a toothpick and take it out when it is clean
Once that's done, you can start thinking about the frosting.
Preheat the oven to 350°F Grease a 9x13 pan Set aside
Add the beans (these should have been soaked overnight and rinsed) to the pot.
You can now add the shredded cheese to the pan.
Fry the onions until golden brown, remove them from the pan, fry the beef in the same pan, add the onions back in.
Place in fridge untill cold
Pour in the stock, and yes, all of it, and give it a good stir.
Dough should be soft, not sticky.
Add the rest of the ingredients and just kind of mix it all up.
Well, let's get started by chopping the onions!
Cut the chicken in cubes. season it. fry it in oil.
Drain the noodles you cooked earlier and toss them with the sauce.
Once the water boils add the pasta and cook it for 9 minutes and while it cooks chop the parsley and grate the cheese and warm the bowls.
Let cool enjoy
Turn on the oven, 350°F, it needs to be hot.
Add in the spinach a handful at a time letting each handful wilt before adding more because it wont all fit in the pan at once.""".split("\n")

CLEAR_CHOICE = """Add the milk, cream or yogurt.
Pour the batter into a loaf pan or muffin tin.
Chill for 2 hours or overnight.
Melt the butter, or margarine for a vegan version.
In a large bowl, mix the oats with honey or maple syrup.
Grill the fish or bake it for 12 minutes.
Serve with rice, noodles or bread.
Stir in the parsley and/or cilantro.
Use a stand mixer or a hand mixer to beat the cream.
Top with cheddar, mozzarella or feta cheese.
Brush with olive oil or melted butter.
Instead of beef, use lentils.
Season with soy sauce or tamari and serve.
Refrigerate for at least 4 hours or up to 2 days.
Deglaze the pan with white wine or chicken broth.
Meanwhile, cook the rice on the stove or in a rice cooker.
Substitute almond milk for the milk if desired.
Sprinkle with walnuts/pecans.
Mash the potatoes with a fork or potato masher until smooth.
Swap the chicken for tofu to make it vegetarian.""".split("\n")

# (the old step, what the AI made of it, what should come out). None: the whole old step.
MESSY_CHOICE = [
    # kept
    ("So now you want to go ahead and add in the milk, cream or yogurt", "Add the milk, cream or yogurt.", "Add the milk, cream or yogurt."),
    ("ok now just put it all in a loaf pan or muffin tin and bake it", "Put it in a loaf pan or muffin tin and bake.", "Put it in a loaf pan or muffin tin and bake."),
    ("You're gonna want to chill the dough for 2 hours or overnight", "Chill the dough for 2 hours or overnight.", "Chill the dough for 2 hours or overnight."),
    ("basically you just stir the honey or maple syrup into the oats", "Stir the honey or maple syrup into the oats.", "Stir the honey or maple syrup into the oats."),
    ("now go ahead and melt the butter, or margarine for a vegan version", "Melt the butter, or margarine for a vegan version.", "Melt the butter, or margarine for a vegan version."),
    # another order
    ("So now you want to go ahead and add in the milk, cream or yogurt.", "Add the yogurt, milk or cream.", "Add the milk, cream or yogurt."),
    ("now you can serve this with rice, noodles or bread", "Serve with bread, rice or noodles.", "Serve with rice, noodles or bread."),
    ("then you just brush it all with olive oil or butter", "Brush with butter or olive oil.", "Brush with olive oil or butter."),
    ("ok so pour this in a loaf pan or muffin tin", "Pour into a muffin tin or loaf pan.", "Pour into a loaf pan or muffin tin."),
    ("you want to top this with cheddar, mozzarella or feta when its hot", "While hot, top with feta, cheddar or mozzarella.", "While hot, top with cheddar, mozzarella or feta."),
    # other words for the same
    ("So now go ahead and add in the milk, cream or yogurt", "Add the milk/cream/yogurt.", "Add the milk, cream or yogurt."),
    ("dont forget to sprinkle on the walnuts/pecans", "Sprinkle on the walnuts or pecans.", "Sprinkle on the walnuts/pecans."),
    ("now we deglaze with the wine or broth and scrape the pan", "Deglaze with either broth or wine and scrape the pan.", None),
    ("you want to mash them with a fork or potato masher until smooth", "Mash until smooth with a potato masher or a fork.", "Mash until smooth with a fork or potato masher."),
    ("ok now mix in the parsley and/or cilantro", "Mix in the parsley or cilantro.", "Mix in the parsley and/or cilantro."),
    # gone
    ("So now you want to go ahead and add in the milk, cream or yogurt and stir", "Add the milk or cream and stir.", None),
    ("you're gonna put this in a loaf pan or muffin tin", "Put this in a loaf pan.", None),
    ("basically serve it with rice, noodles or bread", "Serve with rice or bread.", None),
    ("now you grill the fish or bake it for 12 minutes", "Grill the fish for 12 minutes.", None),
    ("go ahead and brush it with olive oil or butter", "Brush with olive oil and butter.", None),
]

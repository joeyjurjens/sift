"""The made-up journal ``seed_demo`` writes: authors, sections, and per
section its articles plus the paragraphs, headings and quotes their bodies
are assembled from."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    authors: list[str]
    """Who writes for it, its regular first."""
    articles: list[tuple[str, str, list[str]]]
    """Title, standfirst and topics."""
    headings: list[str]
    paragraphs: list[str]
    quotes: list[tuple[str, str]]
    """The quote, and who said it."""


AUTHORS = [
    (
        "Maya Okafor",
        "Travel editor",
        "Maya has crossed four continents by train and writes about slow travel, night ferries and the towns between the famous ones.",
    ),
    (
        "Lars Henriksen",
        "Food writer",
        "A former line cook from Bergen, Lars writes about fermentation, bread and the economics of small restaurants.",
    ),
    (
        "Inès Duval",
        "Design critic",
        "Inès studied architecture in Lyon and reviews furniture, typography and the objects people keep for decades.",
    ),
    (
        "Tomás Rivera",
        "Science correspondent",
        "Tomás covers climate research, astronomy and the people who build instruments for both.",
    ),
    (
        "Hannah Brooks",
        "Gardening columnist",
        "Hannah tends an allotment in Bristol and answers readers' questions about soil, seeds and stubborn slugs.",
    ),
    (
        "Kenji Watanabe",
        "Cities reporter",
        "Kenji reports on housing, public transport and how neighbourhoods change, from Osaka to Rotterdam.",
    ),
    (
        "Priya Raman",
        "Contributing editor",
        "Priya edits the long reads and writes about craft, work and the history of everyday things.",
    ),
    (
        "Elena Petrova",
        "Staff writer",
        "Elena writes about museums, maps and the quieter corners of science and design.",
    ),
]

CATEGORIES = {
    "Travel": "Slow journeys, overlooked towns and the practical side of getting there.",
    "Food": "Cooking, baking, fermenting, and the people behind good kitchens.",
    "Design": "Furniture, typography, architecture and well-made everyday objects.",
    "Science": "Climate, space and the instruments and people behind discoveries.",
    "Gardening": "Soil, seeds, seasons and growing food in small spaces.",
    "Cities": "Housing, transport and how neighbourhoods are made and remade.",
}

SECTIONS = {
    "Travel": Section(
        authors=["Maya Okafor", "Elena Petrova", "Priya Raman"],
        articles=[
            (
                "The night train from Vienna to Venice",
                "Sleeper carriages are back across Europe. We booked a couchette and watched the Alps go by in the dark.",
                ["trains", "slow travel", "europe"],
            ),
            (
                "A week on the Hurtigruten coastal ferry",
                "The working ferry up Norway's coast stops at thirty-four ports. Most passengers are going to the shops.",
                ["ferries", "norway", "slow travel"],
            ),
            (
                "Walking the Lycian Way in shoulder season",
                "Turkey's long-distance coastal path is too hot in summer. In April it is empty, green and full of wild thyme.",
                ["hiking", "turkey", "walking"],
            ),
            (
                "How to pack for a month with one small bag",
                "Three shirts, one jumper, and a surprisingly important laundry bag: a practical guide to travelling light.",
                ["packing", "practical", "slow travel"],
            ),
            (
                "Lisbon beyond the tram 28 queue",
                "The city's famous yellow tram is packed by nine. Its quieter neighbourhoods reward walkers who start early.",
                ["portugal", "walking", "cities"],
            ),
            (
                "Island hopping in the Azores without a car",
                "Buses, small ferries and a bicycle are enough to see volcanic lakes, tea plantations and hot springs.",
                ["portugal", "islands", "ferries"],
            ),
            (
                "Cycling the Danube from Passau to Vienna",
                "Flat, well signposted and lined with apricot orchards, this stretch is the gentlest long cycle route in Europe.",
                ["cycling", "europe", "rivers"],
            ),
            (
                "What a rail pass is actually worth",
                "We priced the same three-week trip with a pass and with single tickets. The answer depends on how you travel.",
                ["trains", "practical", "money"],
            ),
            (
                "Winter in Lapland, minus the reindeer sleigh",
                "Cross-country skiing, sauna and a lot of darkness: a quieter way to spend the polar night.",
                ["finland", "winter", "skiing"],
            ),
            (
                "The small museums of the Scottish Highlands",
                "Village museums run by volunteers tell the region's history better than any castle tour.",
                ["scotland", "museums", "history"],
            ),
        ],
        headings=[
            "Getting there",
            "Where to stay",
            "What it costs",
            "When to go",
            "What we'd do differently",
        ],
        paragraphs=[
            "The first surprise is how little planning it takes. Timetables are published months ahead, seats can be reserved the week before, and the station is in the middle of town rather than an hour's drive away. You arrive where the life of the place is, not at its edge.",
            "Prices vary more than you would expect. Booking early helps on the popular routes, but on regional lines the fare is fixed and the only way to save is to travel outside the morning rush. A rail pass pays off only if you take a long journey on most days.",
            "We stayed in family-run guesthouses wherever we could. Breakfast was usually bread, cheese and strong coffee, and the owners knew which footpaths had washed out after the spring rain, which is more than any booking site could tell us.",
            "Travelling slowly changes what you notice. The landscape shifts gradually, accents change from one valley to the next, and the journey stops being dead time between destinations. It becomes the part of the trip people ask about afterwards.",
            "There are downsides. Connections can be tight, strikes happen, and a missed ferry may mean an unplanned night in a port town. Build in a spare day every week and treat the delays as part of the trip rather than a failure of it.",
            "Local buses are the unsung heroes of rural travel. They run to the schedule of the school day and the market, they stop wherever someone waves, and the driver will often tell you where to get off for the best view.",
            "Shoulder season is the sweet spot. The weather is mild, prices drop by a third, and the places that feel overrun in August become towns again, where people have time to talk.",
        ],
        quotes=[
            (
                "You don't really arrive anywhere by plane. You just stop being somewhere else.",
                "a conductor on the night train",
            ),
            (
                "The ferry is how we get our groceries. The tourists are a bonus.",
                "a shop owner in Ørnes",
            ),
            (
                "Walk early, rest at noon, and always carry more water than you think.",
                "a guesthouse owner on the coast",
            ),
        ],
    ),
    "Food": Section(
        authors=["Lars Henriksen", "Priya Raman", "Elena Petrova"],
        articles=[
            (
                "Sourdough without the mystique",
                "A starter is just flour, water and patience. Here is a schedule that fits around a working week.",
                ["bread", "baking", "fermentation"],
            ),
            (
                "The case for cooking with lentils every week",
                "Cheap, quick and endlessly adaptable, lentils deserve a permanent place on the shopping list.",
                ["vegetarian", "budget", "weeknight"],
            ),
            (
                "Inside a neighbourhood bakery at four in the morning",
                "We spent a night with the bakers who make two thousand loaves before most of the city wakes up.",
                ["bread", "work", "small business"],
            ),
            (
                "Fermenting vegetables in a small kitchen",
                "Sauerkraut, kimchi and pickled carrots need little more than salt, a jar and a cool cupboard.",
                ["fermentation", "vegetables", "preserving"],
            ),
            (
                "What restaurants really pay for ingredients",
                "Menu prices make more sense when you see the invoices. A chef walks us through a week of costs.",
                ["restaurants", "money", "small business"],
            ),
            (
                "A beginner's guide to cast iron pans",
                "Seasoning, cleaning and the one thing you should never cook in it, explained without the folklore.",
                ["cookware", "practical", "kitchen"],
            ),
            (
                "Coffee at home: grind fresh, weigh everything",
                "Two changes make a bigger difference to your morning cup than any expensive machine.",
                ["coffee", "practical", "kitchen"],
            ),
            (
                "The quiet return of the school canteen garden",
                "Schools growing their own salad leaves are changing what children are willing to eat.",
                ["schools", "vegetables", "gardening"],
            ),
            (
                "Preserving the summer: jams with less sugar",
                "Lower-sugar jams keep for months when you understand pectin and acidity.",
                ["preserving", "fruit", "baking"],
            ),
            (
                "Five soups for the first cold week of autumn",
                "From a smoky bean soup to a quick miso broth, these recipes use what is cheap in October.",
                ["soup", "weeknight", "seasonal"],
            ),
        ],
        headings=[
            "The method",
            "What you need",
            "Common mistakes",
            "Making it a habit",
            "A note on ingredients",
        ],
        paragraphs=[
            "Start with good flour and cold water, and resist the urge to rush. Most of the flavour comes from time: a long, cool rise lets the yeast and bacteria do work that no amount of kneading can replace.",
            "Weigh your ingredients. Cups and spoons vary wildly, and the difference between a dense loaf and an open one is often a few grams of water. A cheap kitchen scale is the best tool you can buy.",
            "Salt is not just seasoning in fermentation; it controls which microbes thrive. Two percent of the weight of the vegetables is a reliable starting point, and a little more in warm weather keeps things crisp.",
            "Restaurants run on thin margins. Rent and wages take most of the money, ingredients a third at best, and a single slow month can undo a good year. That is why menus change with the seasons: it is cheaper as well as tastier.",
            "Cast iron rewards regular use. Cook with it often, dry it on the hob, wipe it with a little oil, and the surface improves with every meal. Soaking it overnight is the only real way to ruin it.",
            "Leftovers are a plan, not an accident. Cook a big pot of beans or grains on Sunday and the week's lunches take minutes, with a different sauce or vegetable each day.",
            "Taste as you go. Recipes are written for an average kitchen, an average oven and average produce; yours is none of those, so trust your tongue over the timer.",
        ],
        quotes=[
            (
                "Bread is the most honest thing we sell. You can't hide a bad night in it.",
                "a baker in Utrecht",
            ),
            (
                "If it's on the menu in January, ask yourself where it grew.",
                "a restaurant owner in Copenhagen",
            ),
            ("The jar does the work. You just have to wait.", "a fermentation teacher"),
        ],
    ),
    "Design": Section(
        authors=["Inès Duval", "Priya Raman", "Elena Petrova"],
        articles=[
            (
                "Why the best chairs last fifty years",
                "Joinery, repairable parts and a little restraint: what separates a chair you keep from one you replace.",
                ["furniture", "craft", "longevity"],
            ),
            (
                "The typefaces on your train ticket",
                "Wayfinding type has to be read in a hurry, in bad light, by tired people. Designing it is a discipline of its own.",
                ["typography", "wayfinding", "transport"],
            ),
            (
                "Small apartments, generous rooms",
                "Architects explain how ceiling height, light and a few built-ins make forty square metres feel spacious.",
                ["architecture", "housing", "interiors"],
            ),
            (
                "A short history of the desk lamp",
                "From the Anglepoise to the LED strip, the desk lamp is a century of engineering in one object.",
                ["lighting", "history", "industrial design"],
            ),
            (
                "Designing for repair, not replacement",
                "Screws instead of glue and spare parts for sale: the products built to be fixed by their owners.",
                ["repair", "sustainability", "industrial design"],
            ),
            (
                "What makes a good kitchen knife handle",
                "Balance, grip and material matter more than the steel for most home cooks.",
                ["kitchen", "craft", "materials"],
            ),
            (
                "Colour in public buildings",
                "Hospitals, schools and stations are rediscovering colour as a way to help people find their way.",
                ["colour", "architecture", "wayfinding"],
            ),
            (
                "The return of terrazzo",
                "A floor made from leftover stone chips is back in fashion, and for good reasons.",
                ["materials", "interiors", "sustainability"],
            ),
            (
                "Ceramics studios are booming",
                "Evening classes are full and kilns are booked for months. Why so many people want to make pots.",
                ["ceramics", "craft", "work"],
            ),
            (
                "Designing a map anyone can read",
                "Cartographers on the choices behind a clear map: what to leave out matters most.",
                ["maps", "wayfinding", "typography"],
            ),
        ],
        headings=[
            "Form follows use",
            "The materials",
            "Built to be repaired",
            "What the designers say",
            "Living with it",
        ],
        paragraphs=[
            "Good design rarely announces itself. The handle falls into the hand, the door opens the way you expect, the sign is where you look for it. We notice design mostly when it fails, which is why the best of it goes unpraised.",
            "Materials age, and the question is whether they age well. Solid oak darkens and takes on a patina; veneer chips and peels. Leather softens; plastic cracks. Choosing materials is choosing what an object will look like in twenty years.",
            "Repairability is becoming a selling point again. Manufacturers that publish manuals and sell spare parts find that customers stay loyal, and regulators in several countries now require it for appliances.",
            "Typography in public spaces has one job: to be read quickly by everyone, including people with poor eyesight, people in a hurry and people who don't speak the language. Generous spacing and open letterforms matter more than style.",
            "Small homes depend on good proportions. A high ceiling, a large window and storage built into the walls can make a modest flat feel calm, while the same floor area with low ceilings feels cramped however it is furnished.",
            "Craft is having a revival among people who spend their working day on screens. Making something physical, slowly and imperfectly, offers a satisfaction that is hard to find elsewhere.",
            "The most sustainable object is often the one you already own. Designers increasingly measure success by how long a product stays in use, not by how many are sold.",
        ],
        quotes=[
            (
                "A chair is finished when there is nothing left to take away.",
                "a furniture maker in Copenhagen",
            ),
            (
                "If people have to read the sign twice, the sign is wrong.",
                "a wayfinding designer",
            ),
            (
                "Glue is a decision about the future: that there won't be one.",
                "a repair café volunteer",
            ),
        ],
    ),
    "Science": Section(
        authors=["Tomás Rivera", "Elena Petrova", "Priya Raman"],
        articles=[
            (
                "Listening to glaciers with seismometers",
                "Ice sheets creak, crack and slide. Researchers are learning to hear their movements from miles away.",
                ["climate", "glaciers", "instruments"],
            ),
            (
                "The amateur astronomers who find comets",
                "Backyard telescopes and patient volunteers still make discoveries professional surveys miss.",
                ["astronomy", "citizen science", "comets"],
            ),
            (
                "How weather forecasts got so good",
                "A five-day forecast today is as accurate as a one-day forecast was in the 1980s. Here's what changed.",
                ["weather", "climate", "computing"],
            ),
            (
                "The seed bank in the Arctic",
                "Deep in a Svalbard mountain, a vault keeps a million seed samples as insurance for the world's crops.",
                ["seeds", "agriculture", "norway"],
            ),
            (
                "What tree rings tell us about old droughts",
                "Wood records centuries of rainfall. Scientists are reading it to understand droughts to come.",
                ["climate", "trees", "history"],
            ),
            (
                "Building a telescope mirror by hand",
                "Grinding glass for months to an accuracy of a few millionths of a millimetre, in a garage.",
                ["astronomy", "instruments", "craft"],
            ),
            (
                "The quiet science of soil carbon",
                "Healthy soil stores carbon, but measuring how much is harder than it sounds.",
                ["soil", "climate", "agriculture"],
            ),
            (
                "Why the night sky is getting brighter",
                "Light pollution is growing every year, and astronomers are not the only ones who lose.",
                ["astronomy", "light pollution", "cities"],
            ),
            (
                "Counting birds from their songs",
                "Microphones and software now identify birds by their calls, turning volunteers' recordings into data.",
                ["birds", "citizen science", "computing"],
            ),
            (
                "Ocean floats that dive every ten days",
                "Thousands of robotic floats measure the ocean's temperature from the surface to two kilometres down.",
                ["oceans", "climate", "instruments"],
            ),
        ],
        headings=[
            "How it works",
            "What the data shows",
            "The people behind it",
            "Open questions",
            "Why it matters",
        ],
        paragraphs=[
            "The instrument itself is surprisingly simple. What makes it powerful is the network: hundreds of identical sensors spread across a region, recording continuously, so that a signal seen at one station can be checked against its neighbours.",
            "Volunteers contribute more than many people realise. Amateur observers have discovered comets, catalogued variable stars and recorded bird migrations for decades, and their long, patient records are often the only data that reaches back far enough.",
            "Climate signals are slow and noisy. A single warm year proves nothing; a trend across decades, seen in tree rings, ice cores and ocean temperatures alike, is what convinces researchers that something has changed.",
            "Computing has transformed the field. Models that once ran for weeks now finish overnight, and machine learning helps sort the millions of recordings and images that instruments produce every day.",
            "Funding is the constant worry. Long-term measurements are unglamorous and easy to cut, yet their value grows with every year they continue. A broken record can never be filled in afterwards.",
            "The questions are rarely settled by a single study. Results are checked, repeated with different methods, argued over at conferences and refined, which is slower than a headline suggests but is how confidence is built.",
            "Darkness is a resource. Observatories are built on remote mountains because city light washes out faint stars, and the same light confuses migrating birds and insects.",
        ],
        quotes=[
            (
                "Every measurement we skip is a year of history we will never get back.",
                "an oceanographer",
            ),
            (
                "The sky is the one laboratory everyone already owns.",
                "an amateur astronomer",
            ),
            (
                "The glacier tells you what it's doing. You just have to listen long enough.",
                "a glaciologist",
            ),
        ],
    ),
    "Gardening": Section(
        authors=["Hannah Brooks", "Lars Henriksen", "Maya Okafor"],
        articles=[
            (
                "Starting seeds on a windowsill",
                "Tomatoes, chillies and basil can all be started indoors with nothing more than a bright window and some patience.",
                ["seeds", "indoors", "vegetables"],
            ),
            (
                "No-dig beds for heavy clay soil",
                "Cardboard and compost on top instead of digging: how no-dig gardening rescues difficult ground.",
                ["soil", "no-dig", "compost"],
            ),
            (
                "A balcony that feeds you all summer",
                "Salad leaves, herbs and climbing beans in containers can supply a surprising share of a household's greens.",
                ["containers", "balcony", "vegetables"],
            ),
            (
                "Dealing with slugs without poison",
                "Beer traps, copper tape and night patrols: what actually works against slugs, according to readers.",
                ["pests", "organic", "vegetables"],
            ),
            (
                "Composting in a small garden",
                "A compact bin, the right mix of greens and browns, and a fork are all you need for rich, free compost.",
                ["compost", "soil", "small spaces"],
            ),
            (
                "Planting for bees and butterflies",
                "A few well-chosen flowers can turn a tidy lawn into a feeding station for pollinators.",
                ["pollinators", "flowers", "wildlife"],
            ),
            (
                "Fruit trees for small gardens",
                "Dwarf rootstocks and cordons let you grow apples and pears against a fence.",
                ["fruit", "trees", "small spaces"],
            ),
            (
                "Saving your own seeds",
                "Beans, peas and tomatoes are easy to save, and saved seed adapts to your own garden.",
                ["seeds", "organic", "vegetables"],
            ),
            (
                "Watering wisely in a dry summer",
                "Water deeply and less often, mulch everything, and collect every drop of rain you can.",
                ["water", "drought", "practical"],
            ),
            (
                "The allotment waiting list, and how to get off it",
                "Community gardens and shared plots are a way to start growing while you wait for your own.",
                ["allotments", "community", "cities"],
            ),
        ],
        headings=[
            "Getting started",
            "Soil first",
            "What to grow",
            "Through the seasons",
            "Readers' tips",
        ],
        paragraphs=[
            "Healthy soil comes before everything else. Feed it with compost and leaf mould, avoid walking on beds when they are wet, and keep it covered with mulch or plants so rain and sun don't strip it bare.",
            "Seeds need warmth to germinate and light to grow. A windowsill gives plenty of the first in spring and too little of the second, which is why seedlings stretch towards the glass; turn them daily and move them outside as soon as nights are mild.",
            "Containers dry out quickly. Choose the largest pots you can manage, mix compost with a little garden soil to hold moisture, and water in the evening so less is lost to the sun.",
            "Pests are a sign of an unbalanced garden more than a reason to spray. Encourage frogs, birds and ground beetles with a small pond and some untidy corners, and they will eat more slugs than any trap.",
            "Start small. One well-tended bed produces more than three neglected ones, and success in the first year is what keeps people gardening in the second.",
            "Keep notes. What you sowed, when, and how it did is the most valuable gardening book you will ever own, because it is written for your soil and your weather.",
            "Rainwater is better for plants than tap water and costs nothing. A water butt connected to a shed or garage roof fills after a single heavy shower.",
        ],
        quotes=[
            (
                "Feed the soil, not the plant, and the plant looks after itself.",
                "an allotment holder in Bristol",
            ),
            (
                "The best fertiliser is the gardener's shadow.",
                "an old proverb, quoted by a reader",
            ),
            (
                "Every slug in my garden is a thrush's dinner I haven't served yet.",
                "a reader in Leeds",
            ),
        ],
    ),
    "Cities": Section(
        authors=["Kenji Watanabe", "Maya Okafor", "Elena Petrova"],
        articles=[
            (
                "How Rotterdam learned to live with water",
                "Squares that turn into ponds during storms and parks on top of car parks: a city designed for rain.",
                ["water", "netherlands", "climate"],
            ),
            (
                "The fifteen-minute neighbourhood, measured",
                "We mapped how far residents walk for groceries, schools and doctors in three very different districts.",
                ["walking", "planning", "housing"],
            ),
            (
                "Night buses and the people who ride them",
                "Cleaners, nurses and bakers rely on the night network. A ride from midnight to dawn.",
                ["transport", "work", "night"],
            ),
            (
                "Building homes on top of supermarkets",
                "Cities short of land are putting flats above shops, stations and car parks.",
                ["housing", "planning", "architecture"],
            ),
            (
                "What happened when the street closed to cars",
                "A year after a busy street became pedestrian-only, shop owners, residents and cyclists look back.",
                ["streets", "cycling", "small business"],
            ),
            (
                "Osaka's small shops and long leases",
                "Family businesses survive in central Osaka thanks to leases and habits most cities lost long ago.",
                ["japan", "small business", "housing"],
            ),
            (
                "Trees are the cheapest air conditioning",
                "Street trees cool neighbourhoods by several degrees. Planting them in the right places is harder than it looks.",
                ["trees", "climate", "streets"],
            ),
            (
                "The library as the city's living room",
                "Libraries now lend tools, host repair cafés and offer a warm place to sit for free.",
                ["libraries", "community", "repair"],
            ),
            (
                "Cycling lanes that people actually use",
                "Protected lanes, connected routes and safe junctions: the details that turn a painted line into a network.",
                ["cycling", "transport", "planning"],
            ),
            (
                "Why tram networks are coming back",
                "Cities that tore out their trams in the 1950s are laying new tracks. What changed?",
                ["trams", "transport", "history"],
            ),
        ],
        headings=[
            "The problem",
            "What changed",
            "Who benefits",
            "The objections",
            "What other cities can learn",
        ],
        paragraphs=[
            "Every street is a decision about who it is for. Lanes for cars, space for parking, pavements for walking and trees for shade all compete for the same few metres, and for most of the last century cars won almost every time.",
            "The change was gradual and contested. Residents worried about deliveries and parking, shop owners about customers, and drivers about congestion elsewhere. A trial period, with the street closed but nothing built, let people see what it would be like before anything was permanent.",
            "Public transport works when it is frequent. A bus every five minutes needs no timetable; one every half hour shapes your whole day around it. Frequency, more than speed or comfort, is what persuades people to leave the car at home.",
            "Housing is the issue behind every other issue. When rents rise faster than wages, workers move further out, commutes lengthen, and the shops and services in the centre lose the staff and customers they depend on.",
            "Climate adaptation is now part of ordinary planning. Squares that store rainwater, roofs covered with plants and streets lined with trees cost more to build but less to run, and they make neighbourhoods more pleasant in the meantime.",
            "Small businesses give a street its character. Long leases, modest rents and a steady flow of people on foot keep them going; chain stores can survive anywhere, but a family bakery needs a neighbourhood.",
            "Data helps settle arguments. Counting pedestrians, cyclists and sales before and after a change turns a debate about impressions into one about evidence, and the evidence often surprises both sides.",
        ],
        quotes=[
            (
                "We didn't lose customers. We lost the noise.",
                "a café owner on a car-free street",
            ),
            ("A city is only as good as its worst bus route.", "a transport planner"),
            ("Shade is a public service. Somebody has to plant it.", "a city arborist"),
        ],
    ),
}

DRAFTS = [
    (
        "Draft: a sleeper train guide for 2027",
        "Travel",
        "Maya Okafor",
        "Every overnight route in Europe, with prices and the best berths. Not published yet: Wagtail's admin finds it, the site's search doesn't.",
    ),
    (
        "Draft: the bread issue",
        "Food",
        "Lars Henriksen",
        "Notes for a special issue about bread. A draft, so only editors can find it.",
    ),
    (
        "Draft: repair cafés across Europe",
        "Design",
        "Inès Duval",
        "A map of repair cafés and the volunteers who run them. Unpublished.",
    ),
]

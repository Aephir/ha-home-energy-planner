"""Build ``places.json``, the place names the planner looks for in calendar titles.

Run by hand when the list should change; the integration only ships the result:

    pip install geonamescache==3.0.2
    python tools/build_places.py

Sources: GeoNames (CC BY 4.0) through geonamescache, and Danish country names
from Unicode CLDR (``countries_da.json``).
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import geonamescache

HERE = Path(__file__).parent
OUT = HERE.parent / "custom_components/home_energy_planner/places.json"

MIN_POPULATION = 100_000
MIN_POPULATION_EUROPE = 50_000

# Other names people use, all checked against the names GeoNames knows for the city.
OTHER_NAMES = [
    "\nKøbenhavn",
    "Aarhus",
    "Aalborg",
    "Rom",
    "Roma",
    "Wien",
    "Firenze",
    "Athen",
    "Lissabon",
    "Lisboa",
    "Prag",
    "Praha",
    "Warszawa",
    "Bruxelles",
    "Venedig\nVenezia",
    "Milano",
    "Napoli",
    "Göteborg",
    "Gøteborg",
    "Moskva",
    "Genève",
    "Lucerne",
    "Seville",
    "Nürnberg",
    "Krakow",
    "Cracow\nBukarest",
    "Beograd",
    "Peking",
    "Köln",
    "Cologne",
    "München",
    "Hannover",
    "Hanover",
    "Braunschweig",
    "Zürich",
    "Zurich",
    "Basel\nAntwerpen",
    "Gent",
    "Brügge",
    "Brugge",
    "Bruges",
    "Haag",
    "Rotterdam",
    "Torino",
    "Genova",
    "Marseille",
    "Strasbourg",
    "Zaragoza\nMalaga",
    "Málaga",
    "Cordoba",
    "Córdoba",
    "Porto",
    "Tallinn",
    "Riga",
    "Vilnius",
    "Kiev",
    "Kyiv",
    "Sankt\xa0Petersborg",
    "Istanbul\nMarrakech",
    "Tunis",
    "Kairo",
    "Damaskus",
    "Jerusalem",
    "Teheran",
    "Bombay",
    "Calcutta",
    "Saigon",
    "Singapore",
    "Havana",
    "Havanna\nReykjavik",
    "Helsinki",
    "Helsingfors",
    "Turku",
    "Åbo",
    "Malmö",
    "Malmø",
    "Oslo",
    "Bergen",
    "Stavanger",
    "Trondheim",
    "Tromsø\nLuxembourg",
    "Gdansk",
    "Wroclaw",
    "Breslau",
    "Poznan",
    "Lodz",
    "Thessaloniki",
    "Iraklion",
    "Heraklion",
    "Dubrovnik",
    "Split\nZagreb",
    "Ljubljana",
    "Bratislava",
    "Budapest",
    "Palma",
    "Alicante",
    "Las\xa0Palmas",
    "Santa\xa0Cruz\xa0de\xa0Tenerife\nSan\xa0Francisco",
    "New\xa0York",
    "Washington",
    "Boston",
    "Philadelphia",
    "San\xa0Diego\n",
]

# Regions, islands and smaller resorts that are common destinations (name, latitude, longitude).
REGIONS = {
    "Mallorca": (39.6, 3.0), "Majorca": (39.6, 3.0), "Menorca": (39.9, 4.1),
    "Ibiza": (38.9, 1.4), "Gran Canaria": (27.9, -15.6), "Tenerife": (28.3, -16.6),
    "Lanzarote": (29.0, -13.6), "Fuerteventura": (28.4, -14.0), "La Palma": (28.7, -17.9),
    "Kreta": (35.2, 24.9), "Crete": (35.2, 24.9), "Rhodos": (36.2, 28.0), "Rhodes": (36.2, 28.0),
    "Kos": (36.8, 27.1), "Korfu": (39.6, 19.9), "Corfu": (39.6, 19.9), "Santorini": (36.4, 25.4),
    "Sicilien": (37.6, 14.0), "Sicily": (37.6, 14.0), "Sardinien": (40.1, 9.0),
    "Sardinia": (40.1, 9.0), "Korsika": (42.2, 9.1), "Corsica": (42.2, 9.1),
    "Toscana": (43.4, 11.1), "Tuscany": (43.4, 11.1), "Gardasøen": (45.6, 10.7),
    "Provence": (43.9, 6.0), "Bretagne": (48.2, -2.9), "Normandiet": (49.0, 0.1),
    "Normandy": (49.0, 0.1), "Alperne": (46.5, 9.8), "Skotland": (56.5, -4.0),
    "Scotland": (56.5, -4.0), "England": (52.4, -1.5), "Wales": (52.3, -3.7),
    "Nordirland": (54.6, -6.7), "Bali": (-8.4, 115.2), "Phuket": (7.9, 98.3),
    "Hawaii": (20.8, -156.3), "Florida": (28.0, -81.7), "Californien": (37.2, -119.5),
    "California": (37.2, -119.5), "Madeira": (32.8, -17.0), "Azorerne": (37.8, -25.5),
    "Algarve": (37.1, -8.2), "Zanzibar": (-6.1, 39.3), "Bornholm": (55.1, 14.9),
    "Skåne": (55.9, 13.6), "Småland": (57.0, 14.8), "Lapland": (67.9, 24.0),
    "Lofoten": (68.2, 13.9), "Chamonix": (45.9, 6.9), "Zermatt": (46.0, 7.7),
    "Val Thorens": (45.3, 6.6), "Davos": (46.8, 9.8), "Trysil": (61.3, 12.3),
    "Sälen": (61.2, 13.3), "Åre": (63.4, 13.1), "Hemsedal": (60.9, 8.6),
}  # fmt: skip

# Danish words and first names that are also places. English words come from the
# system word list. These count only after "i", "til", "in", "to" and the like, or in
# events of several days.
AMBIGUOUS = [
    "Rom",
    "Male",
    "Essen",
    "Most",
    "Of",
    "Bar",
    "Halle",
    "Hof",
    "Hagen",
    "Hamm",
    "Same",
    "Man",
    "Is",
    "As",
    "Bor",
    "Kos",
    "Par",
    "Van",
    "Ho",
    "Hue",
    "Ulm",
    "Spa",
    "Baden",
    "Mode",
    "Mor",
    "Tours",
    "Lund",
    "Bari",
    "Pori",
    "Split",
    "Reading",
    "Nice",
    "Bath",
    "Cork",
    "Mali",
    "Oman",
    "Jordan",
    "Georgia",
    "Georgien",
    "Chad",
    "Charlotte",
    "Sofia",
    "Florence",
    "Victoria",
    "Nancy",
    "Jackson",
    "Austin",
    "Lincoln",
    "Madison",
    "Alexandria",
    "Santiago",
    "Diego",
    "Carolina",
    "Aurora",
    "Adelaide",
    "Regina",
    "Salem",
    "Chelsea",
    "Brooklyn",
    "Santos",
    "Martin",
    "Leon",
    "León",
    "Santa",
    "Maria",
    "Vera",
    "Sale",
    "Kent",
    "Mary",
    "Buffalo",
    "Columbus",
    "Phoenix",
    "Mobile",
    "Orange",
    "Ende",
    "Bath",
    "Derby",
    "Dover",
    "Troy",
    "Gera",
    "Moers",
    "Marl",
    "Olga",
    "Lena",
    "Ada",
    "Asti",
]

# More of them, which matter because upper and lower case are treated the same.
AMBIGUOUS += [
    "Lille",
    "Porto",
    "Pisa",
    "Gouda",
    "Gent",
    "Rugby",
    "Roman",
    "Roma",
    "Como",
    "Turkey",
    "Ajax",
    "Adler",
    "Bosse",
    "Celle",
    "Chas",
    "Clovis",
    "Dayton",
    "Eger",
    "Engels",
    "Franca",
    "Gama",
    "Goma",
    "Hassan",
    "Hayes",
    "Irving",
    "Itu",
    "Jena",
    "Kano",
    "Kars",
    "Kennedy",
    "Lages",
    "Laval",
    "Minden",
    "Mitte",
    "Monsanto",
    "Nigel",
    "Norman",
    "Parla",
    "Perm",
    "Pest",
    "Plano",
    "Preston",
    "Provo",
    "Rosetta",
    "Salto",
    "Sano",
    "Springs",
    "Stafford",
    "Stanley",
    "Toyota",
    "Tyler",
    "Vaughan",
    "Virginia",
    "Vladimir",
    "Witten",
    "Orlando",
    "Harlem",
    "Fes",
]

# Everyday words that are also cities hardly anyone travels to.
SKIP = {
    "Bo",
    "Bor",
    "Man",
    "Most",
    "Tema",
    "Bade",
    "Klang",
    "Ise",
    "Ede",
    "Ho",
    "Nada",
    "Pare",
    "Banan",
    "Metro",
    "Same",
    "Manas",
    "Mau",
}


def main() -> None:
    """Write the list."""
    places: dict[str, list] = {}
    cache = geonamescache.GeonamesCache(min_city_population=15000)
    cities = sorted(cache.get_cities().values(), key=lambda c: -c["population"])
    countries = cache.get_countries()
    capitals = {(c["capital"], code) for code, c in countries.items()}

    def add(name: str, country: str, lat: float | None, lon: float | None) -> None:
        # The largest city wins; a country wins over a city.
        if len(name) > 1 and name not in places and name not in SKIP:
            places[name] = [country, lat, lon]

    danish = json.loads((HERE / "countries_da.json").read_text(encoding="utf-8"))
    for code, country in countries.items():
        add(country["name"], code, None, None)
        if code in danish:
            add(danish[code], code, None, None)
    for name, code in {
        "USA": "US", "UK": "GB", "England": "GB", "Holland": "NL", "Tjekkiet": "CZ",
        "Czechia": "CZ", "Bosnien": "BA", "Bosnia": "BA", "Emiraterne": "AE", "Grønland": "GL",
        "Hong Kong": "HK", "Makedonien": "MK", "Storbritannien": "GB", "Elfenbenskysten": "CI",
    }.items():  # fmt: skip
        add(name, code, None, None)
    for name, (lat, lon) in REGIONS.items():
        places.setdefault(name, ["", lat, lon])
    for city in cities:
        europe = city["timezone"].startswith("Europe")
        limit = MIN_POPULATION_EUROPE if europe else MIN_POPULATION
        if city["population"] >= limit or (city["name"], city["countrycode"]) in capitals:
            where = (city["countrycode"], round(city["latitude"], 1), round(city["longitude"], 1))
            add(city["name"], *where)
    missing = []
    for raw in " ".join(OTHER_NAMES).split(" "):
        name = raw.strip().replace("\u00a0", " ")
        for part in filter(None, name.split("\n")):
            match = next(
                (c for c in cities if part == c["name"] or part in c["alternatenames"]), None
            )
            if match is None:
                missing.append(part)
                continue
            lat, lon = round(match["latitude"], 1), round(match["longitude"], 1)
            add(part, match["countrycode"], lat, lon)
    words = {
        w.strip()
        for w in Path("/usr/share/dict/words").read_text(encoding="utf-8").splitlines()
        if w and w[0].islower()
    }
    well_known = {c["name"] for c in cities if c["population"] >= 700_000}
    well_known |= {n for n, place in places.items() if place[1] is None}
    well_known |= {n.strip().replace("\u00a0", " ") for raw in OTHER_NAMES for n in raw.split("\n")}
    unsure = sorted(
        n for n in places if n in AMBIGUOUS or (n.lower() in words and n not in well_known)
    )
    OUT.write_text(
        json.dumps(
            {"source": "GeoNames (CC BY 4.0), Unicode CLDR", "places": places, "ambiguous": unsure},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    sys.stdout.write(f"{len(places)} places, {len(unsure)} ambiguous, missing: {missing}\n")


if __name__ == "__main__":
    main()

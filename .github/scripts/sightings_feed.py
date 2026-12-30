"""Build the Latest Reports feed for Hidden Creatures.

Searches recent news headlines through the GDELT Project, keeps items that mention a creature
from our catalog in a cryptid or folklore context, and writes data/feed/latest.json.

Only the headline, source, date and link are kept. No article text is copied.
Every item is shown in the app as "Reported, unverified".
"""
import csv, json, os, re, sys, time, html
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests

ROOT = os.path.join(os.path.dirname(__file__), "..")
DATA = os.path.join(ROOT, "data")
OUT = os.environ.get("FEED_OUT", os.path.join(DATA, "feed", "latest.json"))
NAMES = os.environ.get("FEED_NAMES", os.path.join(DATA, "creatures-draft.csv"))
UA = "HiddenCreaturesFeed/1.0 (https://vickhandev.github.io; vickhandev@gmail.com)"
KEEP_DAYS = 30
MAX_ITEMS = 300

# Headline searches, run through the GDELT Project's free news index (gdeltproject.org). GDELT's terms allow
# commercial use and republishing with a citation and link, which the app shows under Latest Reports.
# Broad terms catch most stories; the matcher below decides which creature each story is about.
SEARCHES = [   # GDELT refuses long queries, so about six terms each
    'cryptid OR cryptozoology OR "bigfoot sighting" OR sasquatch OR "loch ness monster" OR chupacabra',
    'mothman OR yeti OR "dogman sighting" OR "lake monster" OR "sea serpent" OR "jersey devil"',
    '"thylacine sighting" OR "big cat sighting" OR wendigo OR "mythical creature" OR "monster sighting" OR "mysterious creature"',
    '"UFO sighting" OR "UAP sighting" OR "mysterious lights" OR "strange lights" OR "ghost sighting" OR "haunted house" '
    'OR "paranormal activity" OR "unexplained noise"',
]
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
START = time.time()
FEEDS = [(q, "GDELT") for q in SEARCHES]
# Sources the app no longer uses (terms that don't allow commercial use, or fan sites). Old items from them are dropped.
DROPPED_HOSTS = re.compile(r"news\.google\.com|reddit\.com|phantomsandmonsters\.com|ufosightingsdaily\.com", re.I)
# News roundups that join several stories, and crime or tragedy headlines, never belong in the feed.
SKIP_HEADLINE = re.compile(r"\||\b(accused|charged|arrest\w*|murder\w*|slay\w*|homicide|rape\w*|sex(ual)?|abuse\w*|"
                           r"assault\w*|shooting|stabb\w*|suicide|overdose|kidnap\w*|molest\w*|indicted|sentenced|"
                           r"convicted|manslaughter|killed in|dies|died|dead body)\b", re.I)

CONTEXT = re.compile(r"\b(cryptid|cryptozoolog\w*|sighting|sighted|spotted|monster|creature|legend\w*|myth\w*|folklore|"
                     r"paranormal|ghost|spirit|demon|encounter|footprints?|beast|haunt\w*|supernatural)\b", re.I)
STRONG = re.compile(r"\b(cryptid|cryptozoolog\w*|sighting|sighted|spotted|encounter|footprints?)\b", re.I)
# Names that are also everyday words, brands, places or teams: need a sighting-type word too.
AMBIGUOUS = {"phoenix", "unicorn", "griffin", "kraken", "gnome", "troll", "siren", "golem", "medusa", "hydra",
             "pegasus", "mermaid", "sphinx", "cyclops", "fairy", "titan", "centaur", "dragon", "banshee", "nymph",
             "harpy", "valkyrie", "goblin", "gargoyle", "vampire", "werewolf", "ghoul", "minotaur", "behemoth",
             "leviathan", "chimera", "basilisk", "wyvern", "lilith", "fenrir", "jinn", "djinn", "genie", "elf",
             "naga", "oni", "yeti", "giant", "giants", "capricorn", "ogre", "imp", "angel", "demon", "ghost", "witch", "spirit", "momo", "drac", "baku", "roc", "peri", "mara", "huma", "nat", "ri"}


# Everyday names people use in headlines.
ALIASES = {"Michigan Dogman": ["Dogman"], "Loch Ness Monster": ["Nessie"], "Thylacine sightings": ["Tasmanian tiger"],
           "Yeti": ["Abominable Snowman"], "Ghost Ship (Flying Dutchman)": ["Flying Dutchman"]}

QUALIFIERS = {"creature", "heraldry", "mythology", "folklore", "myth", "legend", "spirit", "face", "elemental",
              "japanese", "chinese", "portugal", "bird", "monster", "sea monster", "water ghost", "hungry ghost"}


SLUG_T = str.maketrans({"ð": "d", "Ð": "d", "þ": "th", "Þ": "th", "æ": "ae", "Æ": "ae", "ø": "o", "Ø": "o", "œ": "oe", "ß": "ss", "ł": "l", "Ł": "l", "ı": "i", "ǫ": "o", "ħ": "h", "đ": "d"})
def slug(n):
    import unicodedata
    n = unicodedata.normalize("NFKD", n.translate(SLUG_T)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", n.lower()).strip("-")


PHENOMENA = [
    ("ufo", re.compile(r"\b(ufos?|uaps?|flying saucers?|unidentified (flying|aerial|anomalous)|lights? (in|over) the sky|mysterious lights?|strange lights?|orbs? (seen|spotted))\b", re.I)),
    ("ghost", re.compile(r"\b(ghosts?|haunt(ed|ing)|apparitions?|poltergeists?|spirits? (seen|caught)|paranormal)\b", re.I)),
    ("creature", re.compile(r"\b(mysterious|strange|unknown|unidentified) (creature|animal|beast)\b|\bcryptid", re.I)),
    ("unexplained", re.compile(r"\b(unexplained|mysterious) (boom|noise|sound|hum)s?\b", re.I)),
]
PLACE = re.compile(r"\b(?:in|near|over|outside|above|at|across|around|from)\s+((?:[A-Z][\w.'’-]+)(?:\s+[A-Z][\w.'’-]+){0,3}(?:,\s*[A-Z][\w.]+(?:\s+[A-Z][\w]+)?)?)")
NOT_PLACES = {"The", "A", "An", "My", "Our", "Your", "His", "Her", "Their", "Halloween", "Christmas", "December", "January",
              "Night", "Video", "Photos", "Watch", "New", "This", "That", "Home", "School", "Area", "Town", "City", "Space"}
GEOCACHE = os.environ.get("FEED_GEOCACHE", os.path.join(os.path.dirname(OUT), "geocache.json"))
_last_geo = [0.0]


def classify(title):
    for kind, rx in PHENOMENA:
        if rx.search(title):
            return kind
    return None


def candidate_places(text):
    out = []
    for m in PLACE.finditer(text):
        p = m.group(1).strip(" .,'’")
        if p.split()[0] in NOT_PLACES or len(p) < 3:
            continue
        out.append(p)
    return out


TLD_COUNTRY = {"uk": "gb", "ie": "ie", "au": "au", "nz": "nz", "ca": "ca", "in": "in", "za": "za", "ph": "ph", "sg": "sg",
               "de": "de", "fr": "fr", "es": "es", "it": "it", "nl": "nl", "jp": "jp", "br": "br", "mx": "mx", "ar": "ar", "my": "my"}
TOWN_TYPES = {"city", "town", "village", "hamlet", "suburb", "municipality", "borough", "neighbourhood", "quarter"}
PLACE_TYPES = TOWN_TYPES | {"county", "state", "province", "region", "island", "administrative", "district"}


def _norm(x):
    import unicodedata
    x = unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower()
    x = re.sub(r"\b(county|city|town|of|the|state|province)\b", " ", x)
    return re.sub(r"[^a-z]+", "", x)


def same_name(query, found):
    """The geocoder's answer must actually be the place the story named (no fuzzy look-alikes)."""
    q, f = _norm(query.split(",")[0]), _norm(found)
    return bool(q) and bool(f) and (q == f or (len(q) >= 5 and (q in f or f in q)))


def country_hint(site):
    m = re.search(r"\.([a-z]{2})/?$", site.strip().lower().rstrip("/"))
    if m and m.group(1) in TLD_COUNTRY:
        return TLD_COUNTRY[m.group(1)]
    if re.search(r"\.gov/?$|\.us/?$", site):
        return "us"
    return None


def geocode(name, cache, cc=None):
    """City-level coordinates for a place name, via OpenStreetMap Nominatim (max 1 request a second, cached).
    Only towns, cities, counties and islands whose name really matches are accepted (wider regions only when
    the story qualifies the name, e.g. "Fresno, California"), and names shared by similar places in different
    countries are skipped, so a vague story never becomes a wrong pin. The news site's country domain (.ie, .co.uk) narrows the search."""
    qualified = "," in name
    key = name.lower() + ("|" + cc if cc else "")
    if key in cache:
        return cache[key]
    wait = 1.1 - (time.time() - _last_geo[0])
    if wait > 0:
        time.sleep(wait)
    _last_geo[0] = time.time()
    res = None
    try:
        params = {"q": name, "format": "jsonv2", "limit": 5, "addressdetails": 0}
        if cc:
            params["countrycodes"] = cc
        r = requests.get("https://nominatim.openstreetmap.org/search", params=params, headers={"User-Agent": UA}, timeout=20)
        if r.status_code == 200 and r.json():
            hits = [g for g in r.json() if g.get("addresstype") in PLACE_TYPES or g.get("type") in PLACE_TYPES]
            hits = [g for g in hits if same_name(name, g.get("name", ""))]
            # "in Ohio" means the state, not Ohio County: a county only counts if the story says county (or names it exactly).
            said_county = re.search(r"county|shire|co\.", name, re.I)
            hits = [g for g in hits if g.get("addresstype") != "county" or said_county
                    or g.get("name", "").lower() == name.split(",")[0].strip().lower()]
            if not qualified:
                hits = [g for g in hits if g.get("addresstype") in TOWN_TYPES or g.get("addresstype") in ("county", "island")]
            pick = hits[0] if hits else None
            # Same name in two countries with similar prominence: too ambiguous to pin.
            if pick and not qualified and not cc and len(hits) > 1:
                country = lambda g: g["display_name"].split(",")[-1].strip()
                rivals = [g for g in hits[1:] if country(g) != country(pick)]
                if rivals and float(rivals[0].get("importance", 0)) > 0.6 * float(pick.get("importance", 0)):
                    pick = None
            if pick:
                parts = [p.strip() for p in pick.get("display_name", name).split(",")]
                res = {"place": parts[0] + (", " + parts[-1] if len(parts) > 1 else ""),
                       "lat": round(float(pick["lat"]), 2), "lon": round(float(pick["lon"]), 2)}
    except (requests.RequestException, ValueError, KeyError):
        return None  # don't cache network errors
    cache[key] = res
    return res


def locate(text, cache):
    text, _, site = text.partition(" ||")
    cc = country_hint(site)
    for p in candidate_places(text)[:3]:
        g = geocode(p, cache, cc)
        if g:
            return g
    return None


def load_names():
    rows = list(csv.DictReader(open(NAMES, encoding="utf-8")))
    release = set()
    rp = os.path.join(DATA, "release1.json")
    if os.path.exists(rp):
        release = {c["name"] for c in json.load(open(rp, encoding="utf-8"))["creatures"]}
    terms = []  # (regex, display name, slug, ambiguous)
    for r in rows:
        name = r["Name"]
        base = re.sub(r"\s*\(.*?\)", "", name).strip()
        base = re.sub(r"\s+(sightings?|myth|legend)$", "", base, flags=re.I)
        alts = [base] + ALIASES.get(name, []) + [a for a in re.findall(r"\((.*?)\)", name) if a.lower() not in QUALIFIERS]
        for a in alts:
            a = a.strip()
            if len(a) < 3:
                continue
            terms.append((re.compile(r"(?<!\w)" + re.escape(a) + r"s?(?!\w)", re.I), name, slug(name),
                          a.lower() in AMBIGUOUS or len(a) <= 4))
    return terms, release


def fetch(query):
    """One GDELT article-list search over the last week, as JSON. GDELT asks for one request every 5 seconds."""
    params = {"query": f"({query}) sourcelang:english", "mode": "artlist", "format": "json",
              "maxrecords": "100", "timespan": "1week", "sort": "datedesc"}
    # GDELT's shared limit often answers 429 to cloud runners, so wait and try again for a while.
    for attempt in range(6):
        if time.time() - START > 12 * 60:
            break
        try:
            time.sleep(6)
            r = requests.get(GDELT, params=params, headers={"User-Agent": UA}, timeout=60)
            if r.status_code == 200 and r.content.lstrip()[:1] == b"{":
                return r.content
            print(f"GDELT answered {r.status_code}: {r.text[:200]!r}", file=sys.stderr)
            if r.status_code in (403, 404):
                return None
        except requests.RequestException as e:
            print(f"GDELT request failed: {e}", file=sys.stderr)
        time.sleep(20 + 10 * attempt)
    return None


def parse(body, default_source):
    """(title, link, source, date, " ||" + site) for each article in a GDELT JSON answer."""
    out = []
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return out
    for a in data.get("articles", []):
        title = html.unescape((a.get("title") or "").strip())
        link = (a.get("url") or "").strip()
        site = (a.get("domain") or "").strip()
        date = a.get("seendate") or ""
        m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z", date)
        if m:
            date = "%s-%s-%sT%s:%s:%s+00:00" % m.groups()
        out.append((title, link, site or default_source, date, " ||" + site))
    return out


def to_dt(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# Headlines about shows, zodiac signs and the like, not the creature.
NOT_ABOUT = re.compile(r"skinwalker ranch|zodiac|horoscope|astrolog|\bnfl\b|\bnhl\b|\bnba\b", re.I)


def match(title, terms):
    if NOT_ABOUT.search(title) or not CONTEXT.search(title):
        return []
    strong = bool(STRONG.search(title))
    found = {}
    for rx, name, sl, amb in terms:
        if rx.search(title) and (strong or not amb):
            found[sl] = name
    return [{"slug": s, "name": n} for s, n in found.items()]


def main():
    terms, release = load_names()
    now = datetime.now(timezone.utc)
    old = {}
    if os.path.exists(OUT):
        for it in json.load(open(OUT, encoding="utf-8")).get("items", []):
            if DROPPED_HOSTS.search(it.get("link", "")) or SKIP_HEADLINE.search(it.get("title", "")):
                continue
            it["creatures"] = match(it["title"], terms)
            if it["creatures"]:
                it["kind"] = "creature"
            else:
                it["kind"] = it.get("kind") if it.get("kind") not in (None, "creature") else classify(it["title"])
            if it["kind"]:
                old[it["link"]] = it
                if "lat" not in it and not it.get("geoTried"):
                    it["relocate"] = True
    seen_titles = {it["title"].lower() for it in old.values()}
    geocache = json.load(open(GEOCACHE, encoding="utf-8")) if os.path.exists(GEOCACHE) else {}
    added = 0
    for url, src in FEEDS:
        body = fetch(url)
        if body:
            print(f"{len(parse(body, src))} articles for: {url[:60]}", file=sys.stderr)
        if not body:
            print("skip", url, file=sys.stderr)
            continue
        for title, link, source, date, desc in parse(body, src):
            if not title or not link or link in old:
                continue
            clean = re.sub(r"\s+", " ", title)
            if clean.lower() in seen_titles or SKIP_HEADLINE.search(clean) or DROPPED_HOSTS.search(link):
                continue
            d = to_dt(date) or now
            if now - d > timedelta(days=KEEP_DAYS):
                continue
            creatures = match(clean, terms)
            kind = "creature" if creatures else classify(clean)
            if not kind or NOT_ABOUT.search(clean):
                continue
            item = {"title": clean, "source": source, "link": link, "date": d.isoformat(),
                    "creatures": creatures,
                    "kind": kind, "label": "Reported, unverified"}
            where = locate(clean + " ||" + desc.rpartition(" ||")[2], geocache)
            if where:
                item.update(where)
            old[link] = item
            seen_titles.add(clean.lower())
            added += 1
    for it in old.values():
        if it.pop("relocate", False):
            it["geoTried"] = True
            where = locate(it["title"], geocache)
            if where:
                it.update(where)
    items = [it for it in old.values() if now - to_dt(it["date"]) <= timedelta(days=KEEP_DAYS)]
    items.sort(key=lambda it: it["date"], reverse=True)
    items = items[:MAX_ITEMS]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(GEOCACHE, "w", encoding="utf-8") as f:
        json.dump(geocache, f, ensure_ascii=False, indent=0, sort_keys=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(), "label": "Reported, unverified",
                   "credit": "Headlines found with the GDELT Project", "creditURL": "https://www.gdeltproject.org/",
                   "items": items}, f, ensure_ascii=False, indent=1)
    print(f"added {added}, total {len(items)}")


if __name__ == "__main__":
    main()

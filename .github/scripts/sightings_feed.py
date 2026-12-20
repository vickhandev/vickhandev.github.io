"""Build the Latest Reports feed for Hidden Creatures.

Reads public news and report feeds (RSS/Atom), keeps items that mention a creature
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

# Google News searches (headline + source + link only). Broad terms catch most stories;
# the matcher below decides which creature each story is about.
SEARCHES = [
    "cryptid sighting", "cryptozoology", "bigfoot sighting", "sasquatch", "loch ness monster",
    "chupacabra", "mothman", "yeti", "skinwalker", "dogman sighting", "lake monster",
    "sea serpent sighting", "thylacine sighting", "big cat sighting", "jersey devil",
    "wendigo", "folklore creature", "mythical creature", "monster sighting", "UMA 未確認生物",
]
FEEDS = [("https://news.google.com/rss/search?q=%s+when:7d&hl=en-US&gl=US&ceid=US:en" % quote_plus(q), "Google News") for q in SEARCHES]
FEEDS += [
    ("https://www.phantomsandmonsters.com/feeds/posts/default?alt=rss", "Phantoms & Monsters"),
    ("https://www.reddit.com/r/Cryptozoology/new/.rss", "r/Cryptozoology"),
    ("https://www.reddit.com/r/bigfoot/new/.rss", "r/bigfoot"),
]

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


def slug(n):
    return re.sub(r"[^a-z0-9]+", "-", n.lower()).strip("-")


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


def fetch(url):
    for attempt in range(3):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
            if r.status_code == 200:
                return r.content
            if r.status_code in (403, 404):
                return None
        except requests.RequestException:
            pass
        time.sleep(3 * (attempt + 1))
    return None


def parse(xml_bytes, default_source):
    out = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return out
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for it in root.iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        link = (it.findtext("link") or "").strip()
        src = it.find("source")
        source = (src.text.strip() if src is not None and src.text else default_source)
        date = it.findtext("pubDate")
        out.append((title, link, source, date))
    for it in root.iter("{http://www.w3.org/2005/Atom}entry"):
        title = html.unescape((it.findtext("a:title", namespaces=ns) or "").strip())
        l = it.find("a:link", ns)
        link = l.get("href") if l is not None else ""
        date = it.findtext("a:updated", namespaces=ns) or it.findtext("a:published", namespaces=ns)
        out.append((title, link, default_source, date))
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
            it["creatures"] = match(it["title"], terms)
            if it["creatures"]:
                old[it["link"]] = it
    seen_titles = {it["title"].lower() for it in old.values()}
    added = 0
    for url, src in FEEDS:
        body = fetch(url)
        if not body:
            print("skip", url, file=sys.stderr)
            continue
        for title, link, source, date in parse(body, src):
            if not title or not link or link in old:
                continue
            clean = re.sub(r"\s+-\s+[^-]+$", "", title) if src == "Google News" else title
            if clean.lower() in seen_titles:
                continue
            d = to_dt(date) or now
            if now - d > timedelta(days=KEEP_DAYS):
                continue
            creatures = match(clean, terms)
            if not creatures:
                continue
            old[link] = {"title": clean, "source": source, "link": link, "date": d.isoformat(),
                         "creatures": creatures,
                         "label": "Reported, unverified"}
            seen_titles.add(clean.lower())
            added += 1
        time.sleep(1)
    items = [it for it in old.values() if now - to_dt(it["date"]) <= timedelta(days=KEEP_DAYS)]
    items.sort(key=lambda it: it["date"], reverse=True)
    items = items[:MAX_ITEMS]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(), "label": "Reported, unverified", "items": items}, f, ensure_ascii=False, indent=1)
    print(f"added {added}, total {len(items)}")


if __name__ == "__main__":
    main()

"""Build the Top 100 order and Trending now list for Hidden Creatures.

Reads creature-articles.csv (app id, English Wikipedia article) and each article's daily page views for
the past year from the Wikimedia API, then writes hidden-creatures/popular.json:
  ranking   every launch creature, most read first, by its typical (median) month over the past year,
            so one viral week doesn't push a creature up the Top 100
  trending  creatures read far more than usual in the past 7 days
If too many requests fail, the old file is left alone.
"""
import csv, datetime, json, os, statistics, sys, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ARTICLES = os.environ.get("POPULAR_ARTICLES", os.path.join(HERE, "creature-articles.csv"))
OUT = os.environ.get("POPULAR_OUT", os.path.join(HERE, "..", "..", "hidden-creatures", "popular.json"))
S = requests.Session()
S.headers["User-Agent"] = "HiddenCreaturesPopular/1.0 (https://vickhandev.github.io; vickhandev@gmail.com)"
DAY = datetime.timedelta(days=1)

TREND_COUNT = 10
TREND_TIMES = 1.5     # at least this many times the usual week
TREND_MIN_WEEK = 1500  # quieter pages jump around by chance
DAMP = 1000           # keeps small pages from outranking big stories


def get(url, **params):
    for attempt in range(6):
        time.sleep(0.1)
        try:
            r = S.get(url, params=params, timeout=30)
        except requests.RequestException:
            time.sleep(2 ** attempt); continue
        if r.status_code == 429 or r.status_code >= 500:
            wait = r.headers.get("Retry-After", "")
            time.sleep(min(int(wait) if wait.isdigit() else 2 ** attempt, 60)); continue
        return r
    return None


def resolve(titles):
    """Follow renames: {title: current title}. A title that now leads to a "which one did you mean?" page is kept."""
    final = {t: t for t in titles}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        r = get("https://en.wikipedia.org/w/api.php", action="query", format="json", redirects=1,
                prop="pageprops", ppprop="disambiguation", titles="|".join(chunk))
        if r is None or r.status_code != 200: continue
        q = r.json().get("query", {})
        step = {n["from"]: n["to"] for k in ("normalized", "redirects") for n in q.get(k, [])}
        unclear = {p["title"] for p in q.get("pages", {}).values() if "disambiguation" in p.get("pageprops", {})}
        for t in chunk:
            new = t
            for _ in range(3): new = step.get(new, new)
            if new not in unclear: final[t] = new
    return final


def daily_views(title, start, end):
    """{date: views}, or None if the request failed."""
    t = urllib.parse.quote(title.replace(" ", "_"), safe="")
    r = get("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
            f"{t}/daily/{start:%Y%m%d}/{end:%Y%m%d}")
    if r is None or r.status_code != 200: return None
    return {datetime.datetime.strptime(i["timestamp"][:8], "%Y%m%d").date(): i["views"] for i in r.json().get("items", [])}


def last_full_day(days, end):
    """The newest day most articles have counts for. Yesterday's may not be published yet."""
    for back in range(7):
        d = end - back * DAY
        if sum(d in v for v in days.values()) >= 0.6 * len(days): return d
    return None


def total(views, last, back, length):
    """Views over `length` days, ending `back` days before `last`."""
    return sum(views.get(last - (back + i) * DAY, 0) for i in range(length))


def rank(rows, days, last):
    """rows: [(id, article)]. Returns (ranking, trending)."""
    ranking, trending, seen = [], [], set()
    for cid, a in rows:
        v = days.get(a) or {}
        ranking.append({"id": cid, "views": int(statistics.median(total(v, last, 30 * m, 30) for m in range(12)) * 12)})
        if a in seen: continue   # two creatures on one page can't both trend
        seen.add(a)
        week = total(v, last, 0, 7)
        usual = statistics.median(total(v, last, 7 * w, 7) for w in range(1, 9))
        if week >= TREND_MIN_WEEK and usual > 0 and week >= TREND_TIMES * usual:
            trending.append({"id": cid, "week": week, "times": round(week / usual, 1), "score": (week + DAMP) / (usual + DAMP)})
    ranking.sort(key=lambda r: -r["views"])   # ties keep the file's order
    trending.sort(key=lambda r: -r["score"])
    for t in trending: del t["score"]
    return ranking, trending[:TREND_COUNT]


def main():
    with open(ARTICLES, encoding="utf-8") as f:
        rows = [(r["id"], r["article"]) for r in csv.DictReader(f)]
    final = resolve(sorted({a for _, a in rows}))
    for a, b in final.items():
        if a != b: print(f"renamed: {a} -> {b}")
    # Views are counted under the title a page had that day, so a renamed page needs its old and new title added up.
    old_titles = {}
    for a, b in final.items():
        if a != b: old_titles.setdefault(b, []).append(a)
    rows = [(cid, final[a]) for cid, a in rows]
    end = datetime.datetime.now(datetime.timezone.utc).date() - DAY
    start = end - 370 * DAY
    current = sorted({a for _, a in rows})
    titles = current + sorted(o for olds in old_titles.values() for o in olds)
    with ThreadPoolExecutor(3) as pool:
        got = dict(zip(titles, pool.map(lambda t: daily_views(t, start, end), titles)))
    for new, olds in old_titles.items():
        both = {}
        for t in [new] + olds:
            for d, n in (got.pop(t, None) or {}).items(): both[d] = both.get(d, 0) + n
        got[new] = both
    failed = [t for t in current if not got[t]]
    print(f"{len(current) - len(failed)} of {len(current)} articles counted")
    if failed: print("no counts:", ", ".join(failed[:20]))
    if len(failed) > 0.02 * len(current): sys.exit("Too many failed; keeping the old list")
    days = {t: v for t, v in got.items() if v}
    last = last_full_day(days, end)
    if not last: sys.exit("No recent day with counts; keeping the old list")
    ranking, trending = rank(rows, days, last)
    out = {"updated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "through": last.isoformat(),
           "source": "English Wikipedia page views", "trending": trending, "ranking": ranking}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":")); f.write("\n")
    print("through", last, "| top 10:", ", ".join(r["id"] for r in ranking[:10]))
    print("trending:", ", ".join(f"{t['id']} x{t['times']}" for t in trending))


if __name__ == "__main__":
    main()

"""Morning SET game email: new records and personal bests, a log of every game played, and all-time games per player (tables).

Usage:
  python records_email.py            build the report and email it (skips the email when nobody played)
  python records_email.py --preview  write records_preview.html next to this script, send nothing
  python records_email.py --hours 72 look back 72 hours instead of "since the last email"
  python records_email.py --force    send even when there is nothing new
  python records_email.py --public --preview --hours 24
                                     read through the public game functions (no token needed);
                                     this is what the cloud morning task runs

Needs, next to this script (both are passwords: never publish, email or paste them):
  supabase_token.txt   the same token run_sql.py uses
  email_settings.txt   three lines:
                         from=you@gmail.com
                         to=you@gmail.com            (several allowed, comma separated)
                         app_password=abcd efgh ijkl mnop   (a Gmail "app password")
Remembers when it last emailed in records_email_state.txt, so a missed morning isn't lost.
Python standard library only.
"""
import datetime as dt
import html
import json
import os
import smtplib
import sys
import urllib.error
import urllib.request
from email.message import EmailMessage

PROJECT_REF = "lmataivwuermuqvzzofr"
HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(HERE, "supabase_token.txt")
SETTINGS_FILE = os.path.join(HERE, "email_settings.txt")
STATE_FILE = os.path.join(HERE, "records_email_state.txt")
PREVIEW_FILE = os.path.join(HERE, "records_preview.html")
LOG_FILE = os.path.join(HERE, "records_email.log")
SITE = "https://michaelbedard-ctrl.github.io/setgame/"
# Public (publishable) key the web page already uses; only reaches the game's own functions.
PUBLIC_URL = "https://lmataivwuermuqvzzofr.supabase.co/rest/v1/rpc/records_feed"
PUBLIC_KEY = "sb_publishable_b5GJ6R2MMBb8CpTN_OhIWQ_GuofEUZW"

# What each number means. (label, better: 'high' or 'low', unit)
# Cumulative totals (tot...) and repeats are left out on purpose.
STATS = {
    "score": ("high score", "high", "pts"),
    "fastest": ("fastest set", "low", "s"),
    "streak": ("longest streak", "high", ""),
    "level": ("highest level", "high", ""),
    "bestMove": ("best single move", "high", "pts"),
    "sets": ("most sets found", "high", ""),
    "right": ("most right answers", "high", ""),
    "pct": ("best accuracy", "high", "%"),
    "lowAvg": ("fastest average per set", "low", "s"),
    "lowMiss": ("fewest misses", "low", ""),
    "peak": ("highest balance", "high", ""),
    "bestWin": ("biggest single win", "high", ""),
    "bestNet": ("biggest profit in a game", "high", ""),
}
# Per game tweaks of the labels above.
MODE_LABELS = {
    "Setris": {"streak": "most sets in one move"},
    "Set Slots": {"score": "best winnings"},
    "Set It Ride": {"score": "best winnings"},
}


def log(msg):
    line = "%s  %s" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M"), msg)
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def read_kv(path):
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip().lower()] = v.strip()
    return out


def query(sql):
    with open(TOKEN_FILE, encoding="utf-8") as f:
        token = f.read().strip()
    req = urllib.request.Request(
        "https://api.supabase.com/v1/projects/%s/database/query" % PROJECT_REF,
        data=json.dumps({"query": sql}).encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                 "User-Agent": "setgame-records-email"},
        method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def num(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def stats_of(row):
    """All the record-worthy numbers in one saved game."""
    extra = row.get("extra") or {}
    if isinstance(extra, str):
        extra = json.loads(extra)
    out = {"score": num(row["score"])}
    f = num(extra.get("fastest"))   # saved in milliseconds
    if f and f > 0:
        out["fastest"] = f / 1000.0
    s = num(extra.get("streak"))
    if s and s > 0:
        out["streak"] = s
    for k, v in (extra.get("special") or {}).items():
        if k in STATS and k not in out:
            n = num(v)
            if n is not None:
                out[k] = n
    # A zero is never a record for "higher is better" (e.g. 0 points, 0 sets).
    return {k: v for k, v in out.items() if v is not None and not (STATS[k][1] == "high" and v <= 0)}


def better(stat, new, old):
    return new < old if STATS[stat][1] == "low" else new > old


def fmt(stat, v):
    unit = STATS[stat][2]
    if unit == "s":
        return "%.1fs" % v
    txt = ("%d" % v) if float(v).is_integer() else ("%.1f" % v)
    if unit == "%":
        return txt + "%"
    if unit == "pts":
        return txt + (" pt" if v == 1 else " pts")
    return txt


def label(mode, stat):
    return MODE_LABELS.get(mode, {}).get(stat, STATS[stat][0])


def settings_of(mode, key):
    """'Setris · Fast start · level drops' -> 'Fast start, level drops'."""
    parts = key.split(" · ")
    if parts and parts[0] == mode:
        parts = parts[1:]
    return ", ".join(parts)


def find_records(rows, since):
    """Walk every saved game in order; collect what the new ones beat."""
    key_best = {}    # (game_key, stat) -> (value, name)        family record for these exact settings
    mode_best = {}   # (mode, stat)     -> (value, name)        best in that game, any settings (score only)
    own_best = {}    # (name, game_key, stat) -> value          personal best
    found = []
    for r in rows:
        name, mode, key = r["name"], r["mode"], r["game_key"]
        when = dt.datetime.fromisoformat(r["played_at"].replace("Z", "+00:00"))
        new = when > since
        for stat, v in stats_of(r).items():
            kb, mb, ob = key_best.get((key, stat)), mode_best.get((mode, stat)), own_best.get((name, key, stat))
            if new:
                rec = {"name": name, "mode": mode, "key": key, "stat": stat, "value": v, "when": when, "own_old": ob}
                if stat == "score" and mb and better(stat, v, mb[0]):
                    rec.update(kind="game", old=mb)
                elif kb and better(stat, v, kb[0]):
                    rec.update(kind="family", old=kb)
                elif ob is not None and better(stat, v, ob):
                    rec.update(kind="personal", old=(ob, name))
                else:
                    rec = None
                if rec:
                    found.append(rec)
            if kb is None or better(stat, v, kb[0]):
                key_best[(key, stat)] = (v, name)
            if stat == "score" and (mb is None or better(stat, v, mb[0])):
                mode_best[(mode, stat)] = (v, name)
            if ob is None or better(stat, v, ob):
                own_best[(name, key, stat)] = v
    # Several records in one sitting: keep the player's final (best) one per settings + stat,
    # remembering where they started the day.
    first, last = {}, {}
    for rec in found:
        k = (rec["name"], rec["key"], rec["stat"])
        first.setdefault(k, rec)
        last[k] = rec
    keep = []
    for k, rec in last.items():
        start = first[k]
        rec["own_old"] = start["own_old"]
        # A record someone else broke later is no longer a record: just a personal best (if it was one).
        if rec["kind"] == "game":
            cur = mode_best[(rec["mode"], rec["stat"])]
        elif rec["kind"] == "family":
            cur = key_best[(rec["key"], rec["stat"])]
        else:
            cur = None
        if cur is not None and better(rec["stat"], cur[0], rec["value"]):
            rec["kind"] = "personal"
        if rec["kind"] == "personal":
            if rec["own_old"] is None or not better(rec["stat"], rec["value"], rec["own_old"]):
                continue
            rec["old"] = (rec["own_old"], rec["name"])
        elif rec["old"][1] == rec["name"] and start.get("kind") in ("game", "family"):
            rec["old"] = start["old"]   # say whose record they took, not their own from earlier today
        keep.append(rec)
    order = {"game": 0, "family": 1, "personal": 2}
    keep.sort(key=lambda x: (order[x["kind"]], x["name"].lower(), x["mode"], x["stat"] != "score"))
    return keep


def order_of(kind):
    return {"game": 0, "family": 1, "personal": 2}[kind]


def sentence(rec):
    """One line you could read out or text to the player."""
    who, mode, stat = rec["name"], rec["mode"], rec["stat"]
    what = label(mode, stat)
    sets = settings_of(mode, rec["key"])
    where = "%s (%s)" % (mode, sets) if sets else mode
    old_v, old_who = rec["old"]
    if rec["kind"] == "game":
        beat = "beating %s's %s" % (old_who, fmt(stat, old_v)) if old_who != who else "beating their own %s" % fmt(stat, old_v)
        return "%s set the all-time %s record in %s: %s, %s, playing %s." % (
            who, what, mode, fmt(stat, rec["value"]), beat, sets or "the standard game")
    if rec["kind"] == "family":
        beat = "beating %s's %s" % (old_who, fmt(stat, old_v)) if old_who != who else "beating their own %s" % fmt(stat, old_v)
        return "%s set the family record for %s in %s: %s, %s." % (who, what, where, fmt(stat, rec["value"]), beat)
    return "%s got a new personal best for %s in %s: %s (was %s)." % (who, what, where, fmt(stat, rec["value"]), fmt(stat, old_v))


HALIFAX_TZ = None
try:
    from zoneinfo import ZoneInfo
    HALIFAX_TZ = ZoneInfo("America/Halifax")
except Exception:  # no tz database: fall back to the machine's local time
    pass
LOG_SKIP = {"mbedard"}   # leave these players out of the game log (the person reading the email)
KIND_ICON = {"game": "\U0001F3C6 all-time", "family": "\U0001F947 family", "personal": "\u2B50 personal best"}


def local(t):
    return t.astimezone(HALIFAX_TZ) if HALIFAX_TZ else t.astimezone()


def clock(t, with_day):
    t = local(t)
    txt = t.strftime("%I:%M %p").lstrip("0")
    return (t.strftime("%a ") + txt) if with_day else txt


def game_log(recent):
    """Games played in the window, oldest first; back-to-back games by the same player with the same settings are one row."""
    rows = []
    days = {local(r["_when"]).date() for r in recent}
    for r in recent:
        if r["name"].lower() in LOG_SKIP:
            continue
        sets = settings_of(r["mode"], r["game_key"])
        last = rows[-1] if rows else None
        if last and last["name"] == r["name"] and last["key"] == r["game_key"]:
            last["scores"].append(num(r["score"]))
            last["end"] = r["_when"]
            continue
        rows.append({"name": r["name"], "mode": r["mode"], "key": r["game_key"], "sets": sets,
                     "scores": [num(r["score"])], "start": r["_when"], "end": r["_when"]})
    out = []
    for g in rows:
        when = clock(g["start"], len(days) > 1)
        if g["end"] != g["start"]:
            when += "\u2013" + clock(g["end"], False)
        sc = ", ".join(("%d" % v) if v is not None and float(v).is_integer() else str(v) for v in g["scores"])
        game = g["mode"] + (" \u00d7%d" % len(g["scores"]) if len(g["scores"]) > 1 else "")
        out.append((when, g["name"], game, g["sets"], sc))
    return out


def record_rows(records):
    out = []
    for r in records:
        old_v, old_who = r["old"]
        was = fmt(r["stat"], old_v) + ("" if old_who == r["name"] or r["kind"] == "personal" else " (%s)" % old_who)
        sets = settings_of(r["mode"], r["key"])
        out.append((r["name"], KIND_ICON[r["kind"]], r["mode"] + (" (%s)" % sets if sets else ""),
                    label(r["mode"], r["stat"]), fmt(r["stat"], r["value"]), was))
    return out


def md_table(head, rows):
    esc = lambda c: str(c).replace("|", "/")
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(esc(c) for c in row) + " |" for row in rows]
    return lines


def html_table(head, rows):
    th = "".join('<th style="text-align:left;padding:4px 8px;border-bottom:2px solid #ccc">%s</th>' % html.escape(h) for h in head)
    trs = "".join("<tr>%s</tr>" % "".join('<td style="padding:4px 8px;border-bottom:1px solid #eee">%s</td>' % html.escape(str(c)) for c in row) for row in rows)
    return '<table style="border-collapse:collapse;font-size:14px">' + "<tr>" + th + "</tr>" + trs + "</table>"


# Games in menu order (any Setris variant counts as Setris).
GAME_ORDER = ["Classic", "Build the Third Card", "Find All Sets", "Set Split", "Beat the Clock", "Time Attack",
              "Set Memory", "Set Square", "Set or Not", "Whack-a-Set", "Set Slots", "Set It Ride", "Setris"]


def public_rpc(fn, args):
    req = urllib.request.Request(PUBLIC_URL.rsplit("/", 1)[0] + "/" + fn, method="POST", data=json.dumps(args).encode("utf-8"),
        headers={"apikey": PUBLIC_KEY, "Content-Type": "application/json", "User-Agent": "setgame-records-email"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def games_per_player():
    """All-time saved games per player and game (from the public stats functions). Returns (head, rows) or None."""
    try:
        names = public_rpc("player_names", {}) + ["Guest"]
        counts = {}
        for n in names:
            st = (public_rpc("player_stats", {"p_name": n}) or {}).get("stats") or {}
            c = {}
            for key, v in st.items():
                game = max([g for g in GAME_ORDER if key == g or key.startswith(g + " ")] or [key.split(" \u00b7")[0]], key=len)
                c[game] = c.get(game, 0) + int(v.get("games") or 0)
            if sum(c.values()):
                counts[n] = c
    except (urllib.error.URLError, OSError, ValueError) as e:
        log("Games per player skipped: %s" % e)
        return None
    who = sorted(counts, key=lambda n: (-sum(counts[n].values()), n.lower()))
    games = [g for g in GAME_ORDER if any(counts[n].get(g) for n in who)]
    games += sorted({g for n in who for g in counts[n] if g not in GAME_ORDER and counts[n][g]})
    rows = [[g] + [counts[n].get(g) or "" for n in who] for g in games]
    rows.append(["TOTAL"] + [sum(counts[n].values()) for n in who])
    return ["Game"] + who, rows


def feedback_since(since):
    """Feedback notes sent since a time (update24.sql feedback_feed). [] when none or not set up yet."""
    try:
        rows = public_rpc("feedback_feed", {"p_since": since.isoformat()}) or []
    except (urllib.error.URLError, OSError, ValueError) as e:
        log("Feedback skipped: %s" % e)
        return []
    out = []
    for r in rows:
        when = clock(dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")), True)
        out.append((when, r["name"], " ".join(str(r["body"]).split())))
    return out


def build(records, since, now, recent):
    span = "%s to %s (Halifax time)" % (clock(since, True), clock(now, True))
    log_rows = game_log(recent)
    players = sorted({r["name"] for r in recent if r["name"].lower() not in LOG_SKIP}, key=str.lower)
    n_games = sum(1 for r in recent if r["name"].lower() not in LOG_SKIP)
    n_rec = len(records)
    bits = ["%d game%s" % (n_games, "" if n_games == 1 else "s")]
    fb = feedback_since(since)
    if fb:
        bits.append("%d feedback note%s" % (len(fb), "" if len(fb) == 1 else "s"))
    if n_rec:
        bits.append("%d record%s/PB%s" % (n_rec, "" if n_rec == 1 else "s", "" if n_rec == 1 else "s"))
    subject = "SET game: " + ", ".join(bits)
    names = []
    for r in records:
        if r["name"] not in names:
            names.append(r["name"])
    if names:
        subject += " (%s)" % ", ".join(names[:4] + (["..."] if len(names) > 4 else []))

    rec_head = ["Player", "Kind", "Game", "Record", "New", "Was"]
    log_head = ["Time", "Player", "Game", "Settings", "Score"]
    text = ["SET game, " + span,
            "%d game%s by %s." % (n_games, "" if n_games == 1 else "s", ", ".join(players) or "nobody"), ""]
    h = ['<div style="font-family:Segoe UI,Arial,sans-serif;max-width:760px;color:#222">',
         '<h2 style="margin:0 0 4px">SET game</h2>',
         '<div style="color:#666;margin-bottom:14px">%s &middot; %s</div>' % (html.escape(span), html.escape(text[1]))]
    if fb:
        fb_head = ["When", "From", "Note"]
        text += ["FEEDBACK (%d)" % len(fb)] + md_table(fb_head, fb) + [""]
        h.append('<h3 style="margin:16px 0 6px">\U0001F4AC Feedback</h3>')
        h.append(html_table(fb_head, fb))
    text.append("RECORDS AND PERSONAL BESTS")
    h.append('<h3 style="margin:16px 0 6px">\U0001F389 Records and personal bests</h3>')
    if records:
        text += md_table(rec_head, record_rows(records))
        h.append(html_table(rec_head, record_rows(records)))
    else:
        text.append("None.")
        h.append("<p>None.</p>")
    text += ["", "GAME LOG"]
    h.append('<h3 style="margin:18px 0 6px">\U0001F4CB Game log</h3>')
    if log_rows:
        text += md_table(log_head, log_rows)
        h.append(html_table(log_head, log_rows))
    else:
        text.append("No games.")
        h.append("<p>No games.</p>")
    gpp = games_per_player()
    if gpp:
        text += ["", "GAMES PER PLAYER (all time)"]
        h.append('<h3 style="margin:18px 0 6px">\U0001F465 Games per player (all time)</h3>')
        text += md_table(gpp[0], gpp[1])
        h.append(html_table(gpp[0], gpp[1]))
    text += ["", "Play: " + SITE]
    h.append('<p style="margin-top:20px"><a href="%s">Open the SET game</a></p></div>' % SITE)
    return subject, "\n".join(text), "\n".join(h)


def main():
    args = sys.argv[1:]
    preview, force = "--preview" in args, "--force" in args
    now = dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(hours=24)
    if "--hours" in args:
        since = now - dt.timedelta(hours=float(args[args.index("--hours") + 1]))
    elif os.path.exists(STATE_FILE) and not preview:
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                since = dt.datetime.fromisoformat(f.read().strip())
        except ValueError:
            pass
        since = max(since, now - dt.timedelta(days=7))

    try:
        if "--public" in args or not os.path.exists(TOKEN_FILE):
            req = urllib.request.Request(PUBLIC_URL, method="POST",
                data=json.dumps({"p_since": since.isoformat()}).encode("utf-8"),
                headers={"apikey": PUBLIC_KEY, "Content-Type": "application/json", "User-Agent": "setgame-records-email"})
            with urllib.request.urlopen(req, timeout=60) as r:
                rows = json.loads(r.read().decode("utf-8"))
        else:
          rows = query("select p.name, r.mode, r.game_key, r.score, r.extra, r.played_at "
                     "from results r join players p on p.id = r.player_id order by r.played_at, r.id")
    except (urllib.error.URLError, OSError, ValueError) as e:
        log("FAILED reading scores: %s" % e)
        return 1
    for r in rows:
        r["_when"] = dt.datetime.fromisoformat(r["played_at"].replace("Z", "+00:00"))
    recent = [r for r in rows if r["_when"] > since]
    records = [r for r in find_records(rows, since) if r["name"].lower() not in LOG_SKIP]
    subject, text, body = build(records, since, now, recent)

    if preview:
        with open(PREVIEW_FILE, "w", encoding="utf-8") as f:
            f.write("<html><head><meta charset='utf-8'><title>%s</title></head><body>%s</body></html>" % (html.escape(subject), body))
        print(subject)
        print(text)
        print("\nPreview written to %s" % PREVIEW_FILE)
        return 0

    if not recent and not force:
        log("Nothing new since %s, no email sent." % since.isoformat())
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write(now.isoformat())
        return 0

    try:
        cfg = read_kv(SETTINGS_FILE)
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, cfg["from"], cfg["to"]
        msg.set_content(text)
        msg.add_alternative("<html><body>%s</body></html>" % body, subtype="html")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
            s.login(cfg["from"], cfg["app_password"].replace(" ", ""))
            s.send_message(msg)
    except (OSError, KeyError, smtplib.SMTPException) as e:
        log("FAILED sending email: %s: %s" % (type(e).__name__, e))
        return 1
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(now.isoformat())
    log("Sent: %s" % subject)
    return 0


if __name__ == "__main__":
    sys.exit(main())

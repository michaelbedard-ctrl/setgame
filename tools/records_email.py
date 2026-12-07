"""Morning email of new SET game records: personal bests and family records.

Usage:
  python records_email.py            build the report and email it (skips the email when nothing is new)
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
    "Set Slots": {"score": "most cashed out"},
    "Set It Ride": {"score": "most cashed out"},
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
    f = num(extra.get("fastest"))
    if f and f > 0:
        out["fastest"] = f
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


def short(rec):
    """Short version for a congratulations note."""
    stat, mode = rec["stat"], rec["mode"]
    v = fmt(stat, rec["value"])
    sets = settings_of(mode, rec["key"])
    if rec["kind"] == "game":
        old_v, old_who = rec["old"]
        was = " (the old record was %s's %s)" % (old_who, fmt(stat, old_v)) if old_who != rec["name"] else ""
        return "new all-time %s %s: %s%s" % (mode, label(mode, stat), v, was)
    kind = "family record" if rec["kind"] == "family" else "personal best"
    return "%s for %s in %s%s: %s" % (kind, label(mode, stat), mode, " (%s)" % sets if sets else "", v)


def notes(records):
    """One ready-to-send congratulations note per player."""
    out = []
    names = []
    for r in records:
        if r["name"] not in names:
            names.append(r["name"])
    for n in names:
        mine = [short(r) for r in records if r["name"] == n]
        if len(mine) == 1:
            body = mine[0][0].upper() + mine[0][1:] + "."
        else:
            mine = ["a " + m for m in mine]
            body = "You got " + "; ".join(mine[:-1]) + "; and " + mine[-1] + "."
        out.append((n, "Congrats %s! \U0001F389 %s Think you can beat it? %s" % (n, body, SITE)))
    return out


def build(records, since, now, games_played, players_active):
    heads = {"game": "All-time game records", "family": "New family records", "personal": "New personal bests"}
    icons = {"game": "\U0001F3C6", "family": "\U0001F947", "personal": "⭐"}
    span = "since %s" % since.astimezone().strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
    n_fam = sum(1 for r in records if r["kind"] != "personal")
    n_pb = len(records) - n_fam
    if records:
        bits = []
        if n_fam:
            bits.append("%d record%s" % (n_fam, "" if n_fam == 1 else "s"))
        if n_pb:
            bits.append("%d personal best%s" % (n_pb, "" if n_pb == 1 else "s"))
        subject = "SET game: %s" % " and ".join(bits)
        # Put the first names in the subject so it reads well on a phone.
        names = []
        for r in records:
            if r["name"] not in names:
                names.append(r["name"])
        subject += " (%s)" % ", ".join(names[:4] + (["..."] if len(names) > 4 else []))
    else:
        subject = "SET game: no new records"

    text = ["SET game records %s" % span,
            "%d game%s played by %d player%s." % (games_played, "" if games_played == 1 else "s",
                                                  players_active, "" if players_active == 1 else "s"), ""]
    h = ['<div style="font-family:Segoe UI,Arial,sans-serif;max-width:640px;color:#222">',
         '<h2 style="margin:0 0 4px">SET game records</h2>',
         '<div style="color:#666;margin-bottom:14px">%s &middot; %d game%s played by %d player%s</div>' % (
             html.escape(span), games_played, "" if games_played == 1 else "s",
             players_active, "" if players_active == 1 else "s")]
    if not records:
        text.append("No new records or personal bests.")
        h.append("<p>No new records or personal bests.</p>")
    for kind in ("game", "family", "personal"):
        group = [r for r in records if r["kind"] == kind]
        if not group:
            continue
        text.append(heads[kind].upper())
        h.append('<h3 style="margin:18px 0 6px">%s %s</h3><ul style="padding-left:20px;margin:0">' % (icons[kind], heads[kind]))
        for r in group:
            s = sentence(r)
            text.append("- " + s)
            h.append('<li style="margin:6px 0">%s</li>' % html.escape(s).replace(
                html.escape(r["name"]), "<b>%s</b>" % html.escape(r["name"]), 1))
        h.append("</ul>")
        text.append("")
    if records:
        text.append("READY-TO-SEND CONGRATULATIONS")
        h.append('<h3 style="margin:18px 0 6px">\U0001F389 Ready-to-send congratulations</h3>')
        for n, note in notes(records):
            text.append(note)
            text.append("")
            h.append('<div style="background:#f3f6fb;border-radius:8px;padding:10px 12px;margin:8px 0">%s</div>' % html.escape(note))
    text.append("Play: " + SITE)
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
    recent = [r for r in rows if dt.datetime.fromisoformat(r["played_at"].replace("Z", "+00:00")) > since]
    records = find_records(rows, since)
    subject, text, body = build(records, since, now, len(recent), len({r["name"] for r in recent}))

    if preview:
        with open(PREVIEW_FILE, "w", encoding="utf-8") as f:
            f.write("<html><head><meta charset='utf-8'><title>%s</title></head><body>%s</body></html>" % (html.escape(subject), body))
        print(subject)
        print(text)
        print("\nPreview written to %s" % PREVIEW_FILE)
        return 0

    if not records and not force:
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

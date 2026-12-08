"""
Rebuild the Users list from what survived in instance/ticket_routing.json
(names, ids, domains, e-mails of everyone tickets were ever assigned to).

    python recover_users.py            # preview only
    python recover_users.py --write    # writes instance/users_backup.json
                                       # -> the next `python app.py` restores it automatically
                                       #    (only if the users table is empty)

Names, ids and the e-mail of each person are read from the history. Role = the team
they were assigned tickets for. Anything guessed is marked in the preview — check
Settings -> Users afterwards.
"""
import os, sys, json, collections
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
ROUTING = os.path.join(BASE, "instance", "ticket_routing.json")
OUT = os.path.join(BASE, "instance", "users_backup.json")
OWNER_IDS = {1}                     # ownership.json "default.owner"

def main(write):
    data = json.load(open(ROUTING, encoding="utf-8"))
    names, roles, emails = {}, collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    seen_mail = set()
    for t in data.values():
        for n, i in zip(t.get("to", []), t.get("to_ids", [])):
            names[i] = n
            roles[i][t.get("domain")] += 1
        for e in t.get("events", []):
            for m in e.get("to", []) + e.get("cc", []):
                if "@" in m: seen_mail.add(m)
            if e.get("kind", "").startswith("assigned") and not e["kind"].startswith("assigned_owner") \
                    and len(e.get("to", [])) == len(t.get("to", [])):
                for i, m in zip(t["to_ids"], e["to"]):
                    if "@" in m: emails[i][m] += 1
    # Owner (id 1) only ever appears as a CC / owner e-mail
    guessed = {}
    used = {m for c in emails.values() for m in c}
    free = sorted(seen_mail - used)
    owner_mail = "bandisubbareddy464@gmail.com"
    if 1 in names and not emails[1] and owner_mail in free:
        emails[1][owner_mail] += 1; free.remove(owner_mail)
    for i in sorted(names):                       # leftovers -> people with no e-mail yet (unverified)
        if not emails[i] and free:
            m = free.pop(0); emails[i][m] += 1; guessed[i] = m
    rows = []
    for i in sorted(names):
        dom = (roles[i].most_common(1) or [(None, 0)])[0][0]
        role = "Manager" if i in OWNER_IDS or dom in (None, "Other") else dom
        mail = emails[i].most_common(1)[0][0] if emails[i] else f"user{i}@recovered.invalid"
        rows.append({"id": i, "username": names[i], "email": mail, "phone": None, "role": role,
                     "created_at": datetime.utcnow().isoformat()})
        flag = "  <-- e-mail UNVERIFIED (guessed)" if i in guessed else ("  <-- no e-mail found, placeholder" if mail.endswith(".invalid") else "")
        print(f"{i:>3}  {names[i]:<20} {role:<13} {mail}{flag}")
    if write:
        json.dump(rows, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        print(f"\nWrote {len(rows)} users to {OUT}\nRestart the backend (python app.py) — it restores them if the users table is empty.")
    else:
        print("\n(preview only — run with --write to save)")

if __name__ == "__main__":
    main("--write" in sys.argv)

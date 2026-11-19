#!/usr/bin/env python3
"""Add or update a note template in OpenWhispr's local database.

  python3 install-template.py [template.json]     (default: clean-transcript.json)

Matches on the template name, so rerunning updates it in place. Back up
~/.config/open-whispr/transcriptions.db first, then restart OpenWhispr.
"""
import json, os, sqlite3, sys, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "clean-transcript.json")
t = json.load(open(path, encoding="utf-8"))
db = sqlite3.connect(os.path.expanduser("~/.config/open-whispr/transcriptions.db"))
sections = json.dumps(t["sections"], ensure_ascii=False)
row = db.execute("select id from actions where name=? and kind='template'", (t["name"],)).fetchone()
if row:
    db.execute("update actions set description=?, prompt=?, icon=?, sections=?, updated_at=CURRENT_TIMESTAMP where id=?",
               (t["description"], t["prompt"], t.get("icon", "file-text"), sections, row[0]))
    print(f"updated '{t['name']}' (id {row[0]})")
else:
    order = (db.execute("select max(sort_order) from actions").fetchone()[0] or 0) + 1
    db.execute("insert into actions(name,description,prompt,icon,is_builtin,sort_order,client_id,kind,sections) values(?,?,?,?,0,?,?,'template',?)",
               (t["name"], t["description"], t["prompt"], t.get("icon", "file-text"), order, str(uuid.uuid4()), sections))
    print(f"added '{t['name']}'")
db.commit()

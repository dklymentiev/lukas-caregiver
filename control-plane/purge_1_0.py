# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

import sqlite3, datetime, os, glob, time

DAYS = int(os.environ.get("LUKAS_RETENTION_DAYS", "30"))
c = sqlite3.connect("/data/lukas.db")
cut = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=DAYS)).isoformat()
n = c.execute("update logs set text_content='' where ts < ? and text_content is not null and text_content!=''", (cut,)).rowcount
c.commit()
cutepoch = time.time() - DAYS * 86400
tn = 0
for f in glob.glob("/data/transcripts/*"):
    try:
        if os.path.isfile(f) and os.path.getmtime(f) < cutepoch:
            os.remove(f); tn += 1
    except Exception:
        pass
print("cleared %d text rows, %d transcript files (>%dd)" % (n, tn, DAYS))

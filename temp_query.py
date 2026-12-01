import sqlite3
conn = sqlite3.connect("dofus-network/data/knowledge/dofus_knowledge.sqlite")
c = conn.cursor()
# Search for objective with "Talk" and "Roki" or similar
c.execute("SELECT * FROM quest_objectives WHERE text_json LIKE '%Roki%' OR text_json LIKE '%roki%'")
for row in c.fetchall():
    print("Objective with Roki:", row)

# Search for objectives with "Talk" in text
c.execute("SELECT * FROM quest_objectives WHERE text_json LIKE '%Talk to%' OR text_json LIKE '%Parler%' OR text_json LIKE '%talk to%'")
for row in c.fetchall():
    if "roki" in row[5].lower() or "Roki" in row[5]:
        print("Talk to Roki:", row)

# Also search for NPC named Roki
c.execute("SELECT * FROM npcs WHERE name_json LIKE '%Roki%' OR name_json LIKE '%roki%'")
for row in c.fetchall():
    print("NPC Roki:", row)

"""Single-agent initial workspace mode, with non-destructive archival."""
import uuid
from .core import timestamp

PRIMARY_NAME = 'NX Primary Agent'

def bootstrap_one(store):
    """Idempotent single-agent startup. History retains archived agent identities."""
    with store.connection() as db:
        columns = {r['name'] for r in db.execute("PRAGMA table_info(agents)")}
        if 'is_active' not in columns:
            db.execute("ALTER TABLE agents ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
        active = [dict(r) for r in db.execute(
            "SELECT * FROM agents WHERE is_active=1 ORDER BY created_at,id")]
        primary = next((a for a in active if a['name'] == PRIMARY_NAME), None)
        if primary is None and len(active) == 1:
            primary = active[0]
        if primary is None:
            previous = db.execute(
                "SELECT * FROM agents WHERE name=? ORDER BY created_at DESC LIMIT 1",
                (PRIMARY_NAME,)).fetchone()
            primary = dict(previous) if previous else None
        if primary is None:
            agent_id = str(uuid.uuid4())
            db.execute("""INSERT INTO agents
                (id,name,role,age,occupation,hobbies,description,knowledge,created_at,is_active)
                VALUES (?,?,?,?,?,?,?,?,?,1)""", (
                agent_id,PRIMARY_NAME,'General AI Assistant',None,'AI agent','',
                'Configurable local AI assistant.',
                'Use provided evidence, follow instructions and report uncertainty.',
                timestamp()))
        else:
            agent_id = primary['id']
        db.execute("UPDATE agents SET is_active=0 WHERE id<>?",(agent_id,))
        db.execute("UPDATE agents SET is_active=1 WHERE id=?",(agent_id,))
        archived = db.execute("SELECT COUNT(*) FROM agents WHERE is_active=0").fetchone()[0]
        return {'id':agent_id,'archived':archived}

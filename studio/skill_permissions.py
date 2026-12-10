SKILLS = frozenset(('open_url','read_page','click','type_text','select_option','scroll','fill_form','screenshot','verify_action','google_forms_inspection','local_browser_qa'))

def initialize(store):
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS agent_permissions (
            agent_id TEXT NOT NULL REFERENCES agents(id),
            skill TEXT NOT NULL, PRIMARY KEY(agent_id,skill))""")

def get_permissions(store, agent_id):
    with store.connection() as db:
        return [r[0] for r in db.execute('SELECT skill FROM agent_permissions WHERE agent_id=? ORDER BY skill',(agent_id,))]

def save_permissions(store, agent_id, skills):
    if not set(skills) <= SKILLS:
        raise ValueError('Unknown skill')
    with store.connection() as db:
        db.execute('DELETE FROM agent_permissions WHERE agent_id=?',(agent_id,))
        db.executemany('INSERT INTO agent_permissions VALUES (?,?)',[(agent_id,s) for s in sorted(set(skills))])
    return get_permissions(store,agent_id)

def require_permissions(store, agent_id, skills):
    missing=set(skills)-set(get_permissions(store,agent_id))
    if missing:
        raise PermissionError('Missing skills: '+', '.join(sorted(missing)))

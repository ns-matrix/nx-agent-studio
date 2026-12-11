"""V7 Form Intelligence Engine — observe once, structure, distribute.

Turns an authorized page or Google Form into a structured JSON schema
(title, description, sections, questions with type/options/required/
constraints) and never submits anything (``submission_enabled`` is always
false). Two extraction paths:

- Google Forms (Mode A): reuses the read-only :mod:`studio.form_inspector`.
- Any other authorized page: generic DOM extraction through the agent's
  isolated browser session (inputs, textareas, selects, radio/checkbox
  groups, fieldset sections).

``extract_once`` implements the V7 optimization: the common source is
extracted a single time and stored as a *shared context* row that is then
distributed to every selected agent (≈83% fewer extractions for 6 agents).
"""
from __future__ import annotations

import logging
import uuid
from urllib.parse import urlsplit

from .models import timestamp

log = logging.getLogger('NX.form_intel')

MAX_QUESTIONS = 200

#: inspector / DOM field type → V7 schema vocabulary
TYPE_MAP = {
    'short_text': 'short_answer', 'text': 'short_answer', 'other': 'short_answer',
    'paragraph': 'paragraph', 'textarea': 'paragraph',
    'email': 'email', 'number': 'number', 'date': 'date', 'time': 'time',
    'radio': 'multiple_choice', 'multiple_choice': 'multiple_choice',
    'checkbox': 'checkboxes', 'checkboxes': 'checkboxes',
    'dropdown': 'dropdown', 'select': 'dropdown',
    'linear_scale': 'linear_scale', 'range': 'linear_scale',
    'rating': 'rating', 'grid_choice': 'multiple_choice_grid',
    'grid_checkbox': 'checkbox_grid', 'unsupported': 'unsupported',
}

#: generic-page extraction script (runs in the page; read-only)
_GENERIC_JS = """
() => {
  const txt = el => ((el && (el.innerText || el.textContent ||
      (el.getAttribute && el.getAttribute('aria-label')) || '')) || '').trim();
  const doc = document;
  const h1 = doc.querySelector('h1');
  const title = (doc.title || (h1 ? txt(h1) : '') || '').trim();
  const meta = doc.querySelector('meta[name="description"]');
  const intro = doc.querySelector('header p, .form-description, [role="doc-intro"]');
  const description = ((meta && meta.content) || (intro ? txt(intro) : '') || '').trim();

  const sections = [];
  const sectionIndex = {};
  [...doc.querySelectorAll('fieldset')].forEach((fs, i) => {
    const legend = fs.querySelector('legend');
    const label = legend ? txt(legend) : ('Section ' + (i + 1));
    const id = 'section_' + (i + 1);
    sectionIndex[id] = label;
    sections.push({id: id, label: label});
  });

  const labelOf = el => {
    let label = '';
    if (el.labels && el.labels.length) label = txt(el.labels[0]);
    if (!label) label = (el.getAttribute('aria-label') || '').trim();
    if (!label) {
      const id = el.getAttribute('id');
      if (id) {
        const lab = doc.querySelector('label[for="' + CSS.escape(id) + '"]');
        if (lab) label = txt(lab);
      }
    }
    if (!label && el.closest) { const wrap = el.closest('label'); if (wrap) label = txt(wrap); }
    if (!label) label = (el.name || el.id || '').replace(/[_-]+/g, ' ').trim();
    return label;
  };
  const optsOf = sel => [...new Set([...doc.querySelectorAll(sel)].map(labelOf).filter(Boolean))];

  const questions = [];
  const seen = new Set();
  [...doc.querySelectorAll('input, textarea, select')].forEach(el => {
    const raw = (el.getAttribute('type') || '').toLowerCase();
    const tag = el.tagName.toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'file'].includes(raw)) return;
    const name = el.getAttribute('name') || '';
    const key = name || el.getAttribute('id') || '';
    if (raw === 'radio' || raw === 'checkbox') {
      if (key && seen.has(key)) return;      // one entry per group
      if (key) seen.add(key);
    }
    const text = labelOf(el);
    if (!text) return;

    let type = 'short_answer';
    if (tag === 'select') type = 'dropdown';
    else if (tag === 'textarea') type = 'paragraph';
    else if (raw === 'radio') type = 'multiple_choice';
    else if (raw === 'checkbox') type = 'checkboxes';
    else if (raw === 'email') type = 'email';
    else if (raw === 'number') type = 'number';
    else if (raw === 'date') type = 'date';
    else if (raw === 'time') type = 'time';
    else if (raw === 'range') type = 'linear_scale';

    let options = [];
    if (tag === 'select') {
      options = [...el.options].map(o => (o.textContent || '').trim()).filter(Boolean);
    } else if (raw === 'radio' && name) {
      options = optsOf('input[type="radio"][name="' + CSS.escape(name) + '"]');
    } else if (raw === 'checkbox' && name) {
      options = optsOf('input[type="checkbox"][name="' + CSS.escape(name) + '"]');
    }

    const constraints = {};
    if (el.hasAttribute('min')) constraints.min = Number(el.getAttribute('min'));
    if (el.hasAttribute('max')) constraints.max = Number(el.getAttribute('max'));
    if (el.hasAttribute('maxlength')) constraints.max_length = Number(el.getAttribute('maxlength'));
    if (el.hasAttribute('step')) constraints.step = el.getAttribute('step');
    if (el.hasAttribute('pattern')) constraints.pattern = el.getAttribute('pattern');

    let section = '';
    const fs = el.closest ? el.closest('fieldset') : null;
    if (fs) {
      const idx = [...doc.querySelectorAll('fieldset')].indexOf(fs);
      if (idx >= 0) section = 'section_' + (idx + 1);
    }
    questions.push({
      id: 'q_' + (questions.length + 1),
      section_id: section,
      text: text.slice(0, 500),
      type: type,
      required: !!(el.required || el.getAttribute('aria-required') === 'true'),
      options: options,
      constraints: constraints,
      supported: true,
      conditional: null
    });
  });
  return {title: title, description: description, sections: sections,
          questions: questions};
}
"""


def policy_for(url: str):
    """Navigation allow-list derived from the supplied URL (HTTPS + its host)."""
    from .browser_engine import NavigationPolicy
    parts = urlsplit(url or '')
    host = (parts.hostname or '').lower()
    if host in ('localhost', '127.0.0.1', '::1') or parts.scheme == 'data' or not host:
        return NavigationPolicy(allowed_hosts=(), https_only=True)
    return NavigationPolicy(allowed_hosts=(host,), https_only=True)


def build_schema(*, url: str, title: str, description: str = '',
                 questions: list[dict], sections: list | None = None,
                 source: str = 'page') -> dict:
    """Normalize observations into the V7 structured form schema."""
    questions = [dict(q) for q in questions[:MAX_QUESTIONS]]
    for i, q in enumerate(questions, 1):
        q.setdefault('id', f'q_{i}')
        q['type'] = TYPE_MAP.get(str(q.get('type', '')), str(q.get('type', '')))
        q.setdefault('section_id', '')
        q.setdefault('text', '')
        q.setdefault('required', False)
        q.setdefault('options', [])
        q.setdefault('constraints', {})
        q.setdefault('conditional', None)
    if sections is None:
        sections = sorted({q['section_id'] for q in questions if q['section_id']})
    return {
        'form_id': 'form_' + uuid.uuid5(uuid.NAMESPACE_URL,
                                        url or title).hex[:12],
        'source': source,
        'url': url,
        'title': (title or '').strip()[:500],
        'description': (description or '').strip()[:2000],
        'mode': 'read_only',
        'sections': sections,
        'questions': questions,
        'submission_enabled': False,
        'extracted_at': timestamp(),
    }


def schema_from_inspector(result: dict, url: str) -> dict:
    """Mode A inspector output (Google Forms) → V7 schema."""
    fields = list(result.get('fields') or [])
    questions = []
    for f in fields:
        questions.append({
            'id': f.get('id') or f'q_{len(questions) + 1}',
            'section_id': f.get('section_id') or '',
            'text': f.get('text') or '',
            'type': f.get('type') or 'unsupported',
            'required': bool(f.get('required')),
            'options': list(f.get('options') or []),
            'row_options': list(f.get('row_options') or []),
            'constraints': dict(f.get('constraints') or {}),
            'supported': bool(f.get('supported', True)),
            'locator': dict(f.get('locator') or {}),
            'conditional': f.get('conditional'),
        })
    sections = list(result.get('sections') or sorted(
        {q['section_id'] for q in questions if q['section_id']}))
    schema = build_schema(url=url, title=result.get('title') or '',
                          description=str(result.get('scope') or ''),
                          questions=questions, sections=sections,
                          source='google_forms')
    schema['inspector'] = {'mode': result.get('mode', 'inspection'),
                           'exported_at': result.get('exported_at')}
    return schema


def ensure_form_schema(data: dict) -> dict:
    """Coerce inspection output / tool-loop schema into the FormSchema shape.

    Handles the two observed shapes: Mode A inspection results (``fields``
    present, ``sections`` as id strings) and tool-loop schemas (``questions``
    instead of ``fields``). Already-valid input passes through unchanged
    apart from defaulted keys. Raises ValueError for non-objects.
    """
    if not isinstance(data, dict):
        raise ValueError('schema must be a JSON object')
    out = dict(data)
    fields = out.get('fields') or out.get('questions') or []
    norm_fields = []
    for i, f in enumerate(fields, 1):
        if not isinstance(f, dict):
            continue
        item = dict(f)
        item.setdefault('id', f'q_{i}')
        item.setdefault('locator', {})
        norm_fields.append(item)
    out['fields'] = norm_fields
    sections = out.get('sections') or []
    norm_sections = []
    for i, s in enumerate(sections):
        if isinstance(s, str) and s:
            norm_sections.append({'id': s,
                                  'title': s.replace('_', ' ').title(),
                                  'index': i})
        elif isinstance(s, dict) and s.get('id'):
            norm_sections.append(s)
    out['sections'] = norm_sections
    out['mode'] = 'inspection'
    out.setdefault('url', '')
    out.setdefault('title', '')
    return out


def extract(url: str, *, ctx=None, browsers=None, agent_id: str = '') -> dict:
    """Read-only extraction of a form/page into structured JSON.

    Google Forms use the Mode A inspector; any other authorized URL is read
    through the agent's isolated browser session (policy derived from URL).
    Nothing is ever modified or submitted.
    """
    from .browser_engine import BrowserError
    from .form_inspector import allowed as google_allowed
    if not isinstance(url, str) or not url.strip():
        raise ValueError('A URL is required for form extraction')
    url = url.strip()
    if google_allowed(url):
        from .form_inspector import inspect_form
        return schema_from_inspector(inspect_form(url), url)

    navigated = False
    if ctx is not None:
        session = ctx.ensure_session(url)
        if ctx.current_url != url:
            session.open_url(url)
            ctx.current_url = url
            navigated = True
    elif browsers is not None:
        session = browsers.create(agent_id, policy=policy_for(url))
        session.open_url(url)
        navigated = True
    else:
        raise ValueError('extract() needs a browser session (ctx or browsers)')
    try:
        raw = session.evaluate(_GENERIC_JS)
    except BrowserError as exc:
        raise BrowserError(
            exc.kind,
            f'Page extraction failed ({exc}). Generic DOM extraction needs '
            'the Playwright engine; the Selenium fallback is not implemented '
            'for V7.') from exc
    raw = raw or {}
    final_url = url
    try:
        final_url = session.page.url or url
    except Exception:  # noqa: BLE001 - keep the requested URL
        pass
    if ctx is not None:
        ctx.current_url = final_url
    schema = build_schema(url=final_url,
                          title=str(raw.get('title') or ''),
                          description=str(raw.get('description') or ''),
                          questions=list(raw.get('questions') or []),
                          sections=list(raw.get('sections') or []),
                          source='page')
    if not schema['sections']:
        schema['sections'] = sorted({q['section_id'] for q in schema['questions']
                                     if q['section_id']})
    schema['browser'] = {'navigated': navigated, 'engine':
                         getattr(session, 'engine', '')}
    return schema


# --------------------------------------------------------------------------- #
# Shared context — extract once, distribute to every selected agent
# --------------------------------------------------------------------------- #
def _row(row) -> dict:
    import json
    item = dict(row)
    item['payload'] = json.loads(item.pop('payload_json') or '{}')
    item['extraction_count'] = int(item.get('extraction_count') or 0)
    return item


def save_shared_context(store, *, kind: str, url: str, title: str,
                        payload: dict, created_by: str = '') -> dict:
    import json
    context_id = 'ctx_' + uuid.uuid4().hex[:12]
    now = timestamp()
    with store.connection() as db:
        db.execute(
            """INSERT INTO shared_context
               (id,kind,source_url,title,payload_json,extraction_count,
                created_by,created_at,updated_at)
               VALUES (?,?,?,?,?,1,?,?,?)""",
            (context_id, kind, url, (title or '')[:500],
             json.dumps(payload, ensure_ascii=False), created_by, now, now))
    log.info('SHARED CONTEXT | created | kind=%s | url=%s', kind, url[:80])
    return get_shared_context(store, context_id)


def get_shared_context(store, context_id: str) -> dict | None:
    with store.connection() as db:
        row = db.execute('SELECT * FROM shared_context WHERE id=?',
                         (context_id,)).fetchone()
    return _row(row) if row else None


def find_shared_context(store, url: str, kind: str | None = None) -> dict | None:
    sql = 'SELECT * FROM shared_context WHERE source_url=?'
    params: list = [url]
    if kind:
        sql += ' AND kind=?'
        params.append(kind)
    sql += ' ORDER BY created_at DESC,id DESC LIMIT 1'
    with store.connection() as db:
        row = db.execute(sql, params).fetchone()
    return _row(row) if row else None


def list_shared_context(store, limit: int = 50) -> list[dict]:
    with store.connection() as db:
        rows = db.execute('SELECT * FROM shared_context '
                          'ORDER BY updated_at DESC,id DESC LIMIT ?',
                          (max(1, min(int(limit), 200)),)).fetchall()
    return [_row(r) for r in rows]


def extract_once(store, url: str, *, kind: str = 'form', ctx=None,
                 browsers=None, agent_id: str = '') -> dict:
    """Reuse an existing context for the same URL, otherwise extract once.

    Returns the context row with ``reused=True`` (no browser work) or
    ``reused=False`` (fresh extraction). Every distribution bumps
    ``extraction_count`` so the dashboard can show extractions saved.
    """
    existing = find_shared_context(store, url, kind=kind)
    if existing:
        with store.connection() as db:
            db.execute('UPDATE shared_context '
                       'SET extraction_count=extraction_count+1, updated_at=? '
                       'WHERE id=?', (timestamp(), existing['id']))
        item = get_shared_context(store, existing['id'])
        item['reused'] = True
        log.info('SHARED CONTEXT | reused | id=%s | distributions=%d',
                 item['id'], item['extraction_count'])
        return item
    schema = extract(url, ctx=ctx, browsers=browsers, agent_id=agent_id)
    item = save_shared_context(store, kind=kind, url=url,
                               title=schema.get('title', ''),
                               payload=schema, created_by=agent_id)
    item['reused'] = False
    return item

"""Mode A — read-only external form inspection (Google Forms).

Extracts visible questions into a structured schema: question IDs, section IDs,
text, field types (short/paragraph/email/number/radio/checkbox/dropdown/scale/
rating/grids/date/time/other), required flags, options, constraints, supported
status and locator metadata. Nested duplicate list items are removed, page text
is treated as untrusted data, and nothing is ever modified or submitted.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from urllib.parse import urlsplit

log = logging.getLogger('NX.inspect')


def allowed(url: str) -> bool:
    p = urlsplit(url)
    return (p.scheme == 'https' and not p.username and not p.password
            and p.port in (None, 443)
            and ((p.hostname == 'forms.gle')
                 or (p.hostname == 'docs.google.com' and p.path.startswith('/forms/'))))


_EXTRA_JS = """
nodes => {
  const text = el => (el && (el.getAttribute('aria-label') || el.getAttribute('data-value')
      || el.innerText || '').trim()) || '';
  const typeOf = n => {
    const radios = [...n.querySelectorAll('[role=radio]')];
    const boxes  = [...n.querySelectorAll('[role=checkbox]')];
    const labels = radios.map(text).filter(Boolean);
    const names  = new Set(radios.map(r => r.getAttribute('name')).filter(Boolean));
    if (n.querySelector('[role=listbox]') || n.querySelector('select')) return 'dropdown';
    if (boxes.length) return names.size > 1 ? 'grid_checkbox' : 'checkbox';
    if (radios.length) {
      if (n.querySelector('table,[role=table]') || names.size > 1) return 'grid_choice';
      if (labels.length && labels.every(l => /^\\d+$/.test(l))) return 'linear_scale';
      if (labels.length && labels.every(l => /^\\d+\\s*star/i.test(l))) return 'rating';
      return 'radio';
    }
    if (n.querySelector('textarea')) return 'paragraph';
    const input = n.querySelector('input');
    if (input) {
      const t = (input.getAttribute('type') || 'text').toLowerCase();
      if (t === 'email') return 'email';
      if (t === 'number') return 'number';
      if (t === 'date') return 'date';
      if (t === 'time') return 'time';
      if (t === 'text' && labels.length === 0 &&
          /other/i.test(text(n.querySelector('[role=heading]')))) return 'other';
      return 'short_text';
    }
    return 'unsupported';
  };
  const optionsOf = (n, kind) => {
    const sel = kind === 'grid_choice' ? '[role=radio]'
              : kind === 'grid_checkbox' ? '[role=checkbox]'
              : '[role=radio],[role=checkbox],[role=option]';
    return [...new Set([...n.querySelectorAll(sel)].map(text).filter(Boolean))];
  };
  const rowsOf = n => [...new Set([...n.querySelectorAll('tr')]
      .map(tr => text(tr.querySelector('th,[role=rowheader]'))).filter(Boolean))];
  const out = [];
  const seen = new Set();
  const headings = [...document.querySelectorAll('[role=heading]')]
      .filter(h => !h.closest('[role=listitem]'));
  nodes.forEach((n, i) => {
    if (n.parentElement && n.parentElement.closest('[role=listitem]')) return; // nested dup
    const heading = n.querySelector('[role=heading]');
    const question = (heading ? heading.innerText : n.innerText.split('\\n')[0] || '').trim();
    if (!question || seen.has(question)) return;
    seen.add(question);
    const type = typeOf(n);
    const input = n.querySelector('input');
    const constraints = {};
    if (input) {
      if (input.hasAttribute('min')) constraints.min = Number(input.getAttribute('min'));
      if (input.hasAttribute('max')) constraints.max = Number(input.getAttribute('max'));
      if (input.hasAttribute('maxlength')) constraints.max_length = Number(input.getAttribute('maxlength'));
      if (input.getAttribute('type') === 'number') {
        constraints.step = input.getAttribute('step') || '1';
      }
    }
    if (type === 'linear_scale') {
      const nums = optionsOf(n, type).map(Number).filter(v => !Number.isNaN(v));
      if (nums.length) { constraints.min = Math.min(...nums); constraints.max = Math.max(...nums); }
    }
    if (type === 'rating') {
      const stars = optionsOf(n, type).map(l => parseInt(l, 10)).filter(v => !Number.isNaN(v));
      if (stars.length) { constraints.min = Math.min(...stars); constraints.max = Math.max(...stars); }
    }
    // Section = count of top-level headings that precede this question.
    let preceding = 0;
    for (const h of headings) {
      if (h.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) preceding++;
      else break;
    }
    const section = 'section_' + (preceding + 1);
    out.push({
      id: 'q_' + (i + 1),
      section_id: section,
      text: question.slice(0, 500),
      type: type,
      required: !!n.querySelector('[aria-required=true]') ||
                !!(heading && heading.innerText.includes('*')),
      options: optionsOf(n, type),
      row_options: (type === 'grid_choice' || type === 'grid_checkbox') ? rowsOf(n) : [],
      constraints: constraints,
      supported: type !== 'unsupported',
      locator: {strategy: 'role', role: 'listitem', index: i, qa: 'q_' + (i + 1)},
      conditional: null
    });
  });
  return out;
}
"""


def inspect_form(url: str) -> dict:
    """Inspect an external Google Form without modifying or submitting it."""
    if not allowed(url):
        raise ValueError('Use a Google Forms HTTPS URL (forms.gle or docs.google.com/forms/)')
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(accept_downloads=False)

            def guard(route):
                req = route.request
                if req.is_navigation_request() and not allowed(req.url):
                    route.abort()
                elif req.method not in ('GET', 'HEAD'):
                    route.abort()  # inspection never mutates or submits
                else:
                    route.continue_()

            page.route('**/*', guard)
            page.goto(url, wait_until='domcontentloaded', timeout=30000)
            page.locator('[role=listitem]').first.wait_for(timeout=15000)
            items = page.locator('[role=listitem]')
            fields = items.evaluate_all(_EXTRA_JS)
            questions = page.locator('[role=listitem]').all_inner_texts()
            result = {
                'mode': 'inspection',
                'title': page.title(),
                'url': page.url,
                'questions': questions,
                'fields': fields,
                'sections': sorted({f['section_id'] for f in fields}),
                'exported_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'scope': 'Visible section only; read-only; no answers or submissions',
            }
            log.info('FORM INSPECT | completed | fields=%d | unsupported=%d',
                     len(fields), sum(1 for f in fields if not f['supported']))
            return result
        finally:
            browser.close()

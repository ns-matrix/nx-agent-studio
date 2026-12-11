"""Form understanding: answer validation and local multi-section fixture builder.

The fixture builder renders any :class:`~studio.models.FormSchema` / benchmark
spec into a self-contained offline HTML page with sections, conditional
visibility, native validation and a deterministic receipt token. This is what
makes benchmarks configurable instead of hardcoded.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
from urllib.parse import quote

from .models import FormField, FormSchema, ValidationIssue, ValidationReport

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


# --------------------------------------------------------------------------- #
# Conditional visibility
# --------------------------------------------------------------------------- #
def condition_met(field: FormField, answers: dict) -> bool:
    """True when the field's ``show_if`` condition is satisfied (or unset)."""
    cond = field.conditional
    if not cond:
        return True
    actual = answers.get(cond.get('field'))
    op = cond.get('op', 'equals')
    expected = cond.get('value')
    if op == 'in':
        return actual in (expected or [])
    if op == 'not_in':
        return actual not in (expected or [])
    if op == 'not_equals':
        return actual != expected
    if op == 'contains':
        return isinstance(actual, str) and str(expected) in actual
    return actual == expected


def _empty(value) -> bool:
    return value is None or value == '' or value == [] or value == {}


# --------------------------------------------------------------------------- #
# Answer validation
# --------------------------------------------------------------------------- #
def validate_answers(schema: FormSchema, answers: dict) -> ValidationReport:
    """Validate an answer map against the schema (types, options, required,
    conditional rules). Never modifies the supplied answers."""
    report = ValidationReport()
    if not isinstance(answers, dict):
        report.valid = False
        report.errors.append(ValidationIssue(
            field_id='*', code='bad_shape', message='Answers must be a JSON object'))
        return report

    report.total = len(schema.fields)
    report.required_total = sum(1 for f in schema.fields if f.required)
    report.unsupported = [f.id for f in schema.fields
                          if not f.supported or f.type == 'unsupported']

    for field in schema.fields:
        if not field.supported or field.type == 'unsupported':
            continue
        visible = condition_met(field, answers)
        value = answers.get(field.id)
        has_value = not _empty(value)
        if has_value:
            report.answered += 1
        if field.required and visible and not has_value:
            report.required_missing.append(field.id)
            report.errors.append(ValidationIssue(
                field_id=field.id, code='required_missing',
                message=f'Required field "{field.text or field.id}" has no answer'))
            continue
        if not has_value:
            continue
        if field.required:
            report.required_answered += 1
        error = _validate_value(field, value)
        if error:
            report.valid = False
            report.errors.append(ValidationIssue(field_id=field.id, code=error[0],
                                                 message=error[1]))

    if report.required_missing:
        report.valid = False
    # Answered counts for coverage
    report.answered = sum(1 for f in schema.fields
                          if f.supported and f.type != 'unsupported'
                          and not _empty(answers.get(f.id)))
    return report


def _validate_value(field: FormField, value) -> tuple[str, str] | None:
    t = field.type
    label = field.text or field.id
    if t in ('short_text', 'paragraph', 'other'):
        if not isinstance(value, str):
            return 'type_error', f'"{label}" requires text'
        c = field.constraints or {}
        if c.get('min_length') and len(value) < c['min_length']:
            return 'too_short', f'"{label}" is shorter than {c["min_length"]} characters'
        if c.get('max_length') and len(value) > c['max_length']:
            return 'too_long', f'"{label}" is longer than {c["max_length"]} characters'
        return None
    if t == 'email':
        if not isinstance(value, str) or not EMAIL_RE.match(value.strip()):
            return 'invalid_email', f'"{label}" requires a valid email address'
        return None
    if t == 'number':
        try:
            num = float(value)
        except (TypeError, ValueError):
            return 'type_error', f'"{label}" requires a number'
        c = field.constraints or {}
        if c.get('min') is not None and num < c['min']:
            return 'out_of_range', f'"{label}" below minimum {c["min"]}'
        if c.get('max') is not None and num > c['max']:
            return 'out_of_range', f'"{label}" above maximum {c["max"]}'
        return None
    if t in ('radio', 'dropdown'):
        if not isinstance(value, str):
            return 'type_error', f'"{label}" requires a single option'
        if field.options and value not in field.options:
            return 'invalid_option', f'"{value}" is not an option of "{label}"'
        return None
    if t == 'checkbox':
        if not isinstance(value, list):
            return 'type_error', f'"{label}" requires a list of options'
        if field.options:
            bad = [v for v in value if v not in field.options]
            if bad:
                return 'invalid_option', f'{bad[0]} is not an option of "{label}"'
        if not value:
            return 'required_missing', f'"{label}" requires at least one option'
        return None
    if t in ('linear_scale', 'rating'):
        maxv = int((field.constraints or {}).get('max', 5))
        minv = int((field.constraints or {}).get('min', 1))
        try:
            num = int(value)
        except (TypeError, ValueError):
            return 'type_error', f'"{label}" requires an integer rating'
        if not (minv <= num <= maxv):
            return 'out_of_range', f'"{label}" must be between {minv} and {maxv}'
        return None
    if t == 'grid_choice':
        if not isinstance(value, dict):
            return 'type_error', f'"{label}" requires a row→column object'
        cols = set(field.options)
        for row, col in value.items():
            if field.row_options and row not in field.row_options:
                return 'invalid_option', f'Unknown grid row "{row}" in "{label}"'
            if cols and col not in cols:
                return 'invalid_option', f'"{col}" is not a column of "{label}"'
        if field.row_options:
            missing = [r for r in field.row_options if r not in value]
            if missing:
                return 'required_missing', f'"{label}" is missing row "{missing[0]}"'
        return None
    if t == 'grid_checkbox':
        if not isinstance(value, dict):
            return 'type_error', f'"{label}" requires a row→list object'
        cols = set(field.options)
        for row, picks in value.items():
            if field.row_options and row not in field.row_options:
                return 'invalid_option', f'Unknown grid row "{row}" in "{label}"'
            if not isinstance(picks, list):
                return 'type_error', f'Grid row "{row}" requires a list'
            bad = [p for p in picks if cols and p not in cols]
            if bad:
                return 'invalid_option', f'"{bad[0]}" is not a column of "{label}"'
        return None
    if t == 'date':
        if not isinstance(value, str) or not re.match(r'^\d{4}-\d{2}-\d{2}$', value):
            return 'invalid_date', f'"{label}" requires an ISO date (YYYY-MM-DD)'
        return None
    if t == 'time':
        if not isinstance(value, str) or not re.match(r'^\d{2}:\d{2}$', value):
            return 'invalid_time', f'"{label}" requires time (HH:MM)'
        return None
    return None


# --------------------------------------------------------------------------- #
# Local fixture builder
# --------------------------------------------------------------------------- #
def receipt_token(spec) -> str:
    """Deterministic receipt token for a schema (verified after submission)."""
    payload = json.dumps({'t': getattr(spec, 'title', ''), 'f': [
        {'i': f.id, 's': f.section_id} for f in spec.fields]}, sort_keys=True)
    return 'RECEIPT-' + hashlib.sha256(payload.encode()).hexdigest()[:10].upper()


def _esc(text: str) -> str:
    return html_lib.escape(str(text), quote=True)


def _input_html(field: FormField) -> str:
    fid, label = field.id, _esc(field.text or field.id)
    req = ' required' if field.required else ''
    c = field.constraints or {}
    t = field.type
    if t == 'short_text':
        return (f'<input type="text" data-qa="{fid}" name="{fid}"{req} '
                f'maxlength="{c.get("max_length", 500)}">')
    if t == 'paragraph':
        return f'<textarea data-qa="{fid}" name="{fid}"{req} rows="3"></textarea>'
    if t == 'email':
        return f'<input type="email" data-qa="{fid}" name="{fid}"{req}>'
    if t == 'number':
        mn = f' min="{c["min"]}"' if c.get('min') is not None else ''
        mx = f' max="{c["max"]}"' if c.get('max') is not None else ''
        return f'<input type="number" data-qa="{fid}" name="{fid}"{req}{mn}{mx} step="any">'
    if t == 'date':
        return f'<input type="date" data-qa="{fid}" name="{fid}"{req}>'
    if t == 'time':
        return f'<input type="time" data-qa="{fid}" name="{fid}"{req}>'
    if t == 'dropdown':
        opts = ''.join(f'<option value="{_esc(o)}">{_esc(o)}</option>'
                       for o in field.options)
        return f'<select data-qa="{fid}" name="{fid}"{req}><option value="">{chr(8212)} choose</option>{opts}</select>'
    if t == 'radio':
        opts = ''.join(
            f'<label class="nx-opt"><input type="radio" name="{fid}" value="{_esc(o)}" '
            f'data-qa="{fid}:{_esc(o)}"{req}> {_esc(o)}</label>' for o in field.options)
        return f'<div class="nx-group" data-qa-group="{fid}">{opts}</div>'
    if t == 'checkbox':
        opts = ''.join(
            f'<label class="nx-opt"><input type="checkbox" name="{fid}" value="{_esc(o)}" '
            f'data-qa="{fid}:{_esc(o)}"> {_esc(o)}</label>' for o in field.options)
        return f'<div class="nx-group" data-qa-group="{fid}">{opts}</div>'
    if t in ('linear_scale', 'rating'):
        lo = int(c.get('min', 1))
        hi = int(c.get('max', 5))
        opts = ''.join(
            f'<label class="nx-opt"><input type="radio" name="{fid}" value="{n}" '
            f'data-qa="{fid}:{n}"{req}> {n}</label>' for n in range(lo, hi + 1))
        return f'<div class="nx-group nx-scale" data-qa-group="{fid}">{opts}</div>'
    if t == 'grid_choice':
        cols = ''.join(f'<th>{_esc(o)}</th>' for o in field.options)
        rows = ''.join(
            '<tr><th>%s</th>%s</tr>' % (
                _esc(r),
                ''.join(f'<td><input type="radio" name="{fid}:{_esc(r)}" '
                        f'value="{_esc(o)}" data-qa="{fid}:{_esc(r)}:{_esc(o)}"{req}></td>'
                        for o in field.options))
            for r in field.row_options)
        return (f'<table class="nx-grid" data-qa-group="{fid}"><thead><tr><th></th>'
                f'{cols}</tr></thead><tbody>{rows}</tbody></table>')
    if t == 'grid_checkbox':
        cols = ''.join(f'<th>{_esc(o)}</th>' for o in field.options)
        rows = ''.join(
            '<tr><th>%s</th>%s</tr>' % (
                _esc(r),
                ''.join(f'<td><input type="checkbox" name="{fid}:{_esc(r)}" '
                        f'value="{_esc(o)}" data-qa="{fid}:{_esc(r)}:{_esc(o)}"></td>'
                        for o in field.options))
            for r in field.row_options)
        return (f'<table class="nx-grid" data-qa-group="{fid}"><thead><tr><th></th>'
                f'{cols}</tr></thead><tbody>{rows}</tbody></table>')
    if t == 'other':
        opts = ''.join(f'<option value="{_esc(o)}">' for o in field.options)
        return (f'<input list="dl-{fid}" data-qa="{fid}" name="{fid}"{req} '
                f'placeholder="Other (specify)"><datalist id="dl-{fid}">{opts}</datalist>')
    return (f'<div class="nx-unsupported" data-qa="{fid}">Unsupported field type '
            f'"{_esc(t)}" — skipped</div>')


def build_fixture_html(spec) -> str:
    """Render a schema/spec into an offline multi-section form with receipt."""
    sections = list(spec.sections) or []
    fields = list(spec.fields)
    if not sections:
        seen = list(dict.fromkeys(f.section_id for f in fields)) or ['section_1']
        from .models import FormSection
        sections = [FormSection(id=s, title=s.replace('_', ' ').title(), index=i)
                    for i, s in enumerate(seen)]

    token = receipt_token(spec)
    body_parts: list[str] = []
    for i, section in enumerate(sections):
        sfields = [f for f in fields if f.section_id == section.id]
        if not sfields and i != 0:
            continue
        blocks = []
        for f in sfields:
            cond = ''
            if f.conditional:
                cond = (f' data-show-if=\'{json.dumps(f.conditional)}\' hidden')
            blocks.append(
                f'<fieldset class="nx-field" data-qa-field="{f.id}"{cond}>'
                f'<legend>{_esc(f.text or f.id)}'
                f'{" <span class=nx-req>*</span>" if f.required else ""}</legend>'
                f'{_input_html(f)}</fieldset>')
        nxt = ('<button type="button" data-qa="next-%s">Next</button>' % _esc(section.id)
               if i < len(sections) - 1 else
               '<button type="submit" data-qa="submit">Submit</button>')
        hidden = '' if i == 0 else ' hidden'
        body_parts.append(
            f'<section class="nx-section" data-qa="section-{_esc(section.id)}"{hidden}>'
            f'<h2>{_esc(section.title or section.id)}</h2>{"".join(blocks)}{nxt}</section>')

    script = """
const form=document.getElementById('nxF');
function evalCond(c){const el=form.querySelector('[name="'+CSS.escape(c.field)+'"]');let v;
 if(el){v=el.type==='radio'?(form.querySelector('[name="'+CSS.escape(c.field)+'"]:checked')||{}).value
  :el.type==='checkbox'?null:el.value;}
 else{const g=form.querySelector('[data-qa-group="'+CSS.escape(c.field)+'"]');
  if(g){const r=g.querySelector('input:checked');v=r?r.value:null;}}
 if(c.op==='in')return Array.isArray(c.value)&&c.value.includes(v);
 if(c.op==='not_in')return !(Array.isArray(c.value)&&c.value.includes(v));
 if(c.op==='not_equals')return v!==c.value;
 if(c.op==='contains')return typeof v==='string'&&v.includes(c.value);
 return v===c.value;}
function syncCond(){form.querySelectorAll('[data-show-if]').forEach(fs=>{
  fs.hidden=!evalCond(JSON.parse(fs.dataset.showIf));
  fs.querySelectorAll('input,select,textarea').forEach(i=>{if(fs.hidden)i.removeAttribute('required')});});}
form.addEventListener('input',syncCond);form.addEventListener('change',syncCond);syncCond();
function visibleFields(){return [...form.querySelectorAll('.nx-field')].filter(f=>!f.hidden);}
function checkSection(sec){
  const fields=[...(sec?sec.querySelectorAll('.nx-field'):form.querySelectorAll('.nx-field'))]
    .filter(f=>!f.hidden);
  let ok=true;
  fields.forEach(f=>{[...f.querySelectorAll('input,select,textarea')].forEach(i=>{
    if(!i.checkValidity()){ok=false;i.setAttribute('aria-invalid','true');}});});
  return ok;}
form.querySelectorAll('[data-qa^="next-"]').forEach(b=>b.onclick=()=>{
  const sec=b.closest('.nx-section');
  if(!checkSection(sec)){return;}
  sec.hidden=true;
  const all=[...form.querySelectorAll('.nx-section')];
  all[all.indexOf(sec)+1].hidden=false;window.scrollTo(0,0);});
form.onsubmit=e=>{e.preventDefault();syncCond();
  const bad=visibleFields().some(f=>[...f.querySelectorAll('input,select,textarea')]
    .some(i=>!i.checkValidity()));
  if(bad){
    const first=[...form.querySelectorAll('input,select,textarea')]
      .find(i=>i.offsetParent!==null&&!i.checkValidity());if(first)first.focus();return;}
  form.hidden=true;const r=document.getElementById('receipt');r.hidden=false;
  r.textContent=%s;};
""" % json.dumps(token)
    css = """
body{font:15px/1.5 system-ui,sans-serif;margin:0;background:#f4f6fb;color:#16213a}
#nxF{max-width:720px;margin:24px auto;background:#fff;border:1px solid #d7deea;
 border-radius:10px;padding:22px}
.nx-section h2{margin-top:0;font-size:18px}
.nx-field{border:1px solid #e2e8f2;border-radius:8px;margin:12px 0;padding:10px 14px}
.nx-field legend{font-weight:600;padding:0 6px}
.nx-req{color:#c0392b}
input,select,textarea{width:100%;box-sizing:border-box;padding:8px;margin-top:6px;
 border:1px solid #c4cede;border-radius:6px;font:inherit}
.nx-opt{display:block;margin:5px 0}
.nx-opt input{width:auto;margin-right:7px}
.nx-grid{border-collapse:collapse;width:100%;margin-top:8px}
.nx-grid th,.nx-grid td{border:1px solid #d7deea;padding:7px;text-align:center}
.nx-grid thead th{background:#eef2f8}
button{background:#2563eb;color:#fff;border:0;border-radius:7px;padding:10px 18px;
 font:inherit;font-weight:600;cursor:pointer;margin-top:12px}
#receipt{max-width:720px;margin:24px auto;background:#e7f8ef;border:1px solid #7bd8a6;
 border-radius:10px;padding:26px;text-align:center;font-size:20px;font-weight:700;
 color:#0f6b41}
"""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<title>{_esc(getattr(spec, "title", "NX fixture"))}</title>'
            f'<style>{css}</style></head><body>'
            f'<form id="nxF">{"".join(body_parts)}</form>'
            f'<p id="receipt" data-qa="receipt" hidden></p>'
            f'<script>{script}</script></body></html>')


def fixture_url(spec) -> str:
    return 'data:text/html;charset=utf-8,' + quote(build_fixture_html(spec))


def spec_from_dict(data: dict):
    """Build a FormSchema from a plain dict (imported benchmark schema)."""
    return FormSchema.model_validate(data)

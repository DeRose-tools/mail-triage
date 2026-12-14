"""Private, self-contained HTML from saved archive data. Never reads native Mail."""
import base64
import hashlib
from html import escape
import json
from pathlib import Path
from string import Template
import sys
import webbrowser
from .common import PRIORITIES, boolean, parse_time
from .installation import private_write
from .publishing import export_data
from .queries import latest_analysis

LABELS = {'urgent': 'Urgent', 'important': 'Important', 'normal': 'Normal',
          'low': 'Low priority', 'unclassified': 'Not yet analyzed'}


def e(value):
    return escape(str(value if value is not None else ''), quote=True)


def badge(label, kind=''):
    return '<span class="badge %s">%s</span>' % (e(kind), e(label))


def stamp(value, time_zone):
    if not value:
        return ''
    from zoneinfo import ZoneInfo
    return parse_time(value).astimezone(ZoneInfo(time_zone)).strftime('%Y-%m-%d %H:%M')


def action_item(action):
    details = [action.get('owner'), action.get('status')]
    if action.get('due'):
        due = action['due'] if action.get('due_kind') == 'date' else stamp(action['due'], action['time_zone'])
        details.append('Due: '+due+(' ('+action['time_zone']+')' if action.get('due_kind') != 'date' else ''))
    return '<li><strong>%s</strong><div class="muted small">%s</div></li>' % (e(action['title']), e(' · '.join(v for v in details if v)))


def render(data):
    """All archive/model text is escaped; only the fixed bundled script executes."""
    groups = {key: [] for key in (*PRIORITIES, 'unclassified')}
    for row in data['threads']:
        key = row['priority'] if row['analysis_id'] or row.get('priority_source') == 'user' else 'unclassified'
        groups[key].append(row)
    sections, links = [], []
    action_count = sum(a['status'] != 'done' for row in data['threads'] for a in row['actions'])
    for key, rows in groups.items():
        links.append('<a href="#%s">%s <span>%d</span></a>' % (key, LABELS[key], len(rows)))
        cards = []
        for row in rows:
            flags = [badge(row['status']), badge(row['category'])] if row.get('category') else [badge(row['status'])]
            if not row['analysis_id']: flags.append(badge('Awaiting analysis', 'warning'))
            elif row['memory_stale']: flags.append(badge('Summary needs updating', 'warning'))
            if row['needs_review']: flags.append(badge('Needs review', 'warning'))
            if row['coverage'].get('complete') is not True: flags.append(badge('Incomplete context', 'warning'))
            pending = [a for a in row['actions'] if a['status'] != 'done']
            done = [a for a in row['actions'] if a['status'] == 'done']
            tasks = '<ul class="actions">'+''.join(action_item(a) for a in pending)+'</ul>' if pending else '<p class="muted">No open action recorded.</p>'
            if done:
                tasks += '<details><summary>Completed actions (%d)</summary><ul class="actions">%s</ul></details>' % (len(done), ''.join(action_item(a) for a in done))
            attribution = ' · '.join(v for v in (row.get('provider'), row.get('model')) if v) or 'No saved model analysis'
            cards.append('<article class="thread" data-status="%s" data-review="%s"><div class="badges">%s</div><h3>%s</h3><div class="muted small">%s · %s · %d messages</div><p class="summary">%s</p><p class="reason"><strong>Priority:</strong> %s</p><h4>Actions to do</h4>%s<details><summary>Thread details</summary><p class="small">Latest correspondent: %s<br>Latest direction: %s<br>Analysis: %s<br>Thread ID: %s</p></details></article>' % (
                e(row['status']), 'true' if row['needs_review'] else 'false', ''.join(flags), e(row['subject'] or '(No subject)'),
                e(', '.join(row['accounts']) or 'Archived account'), e(row['date']+' '+row['time']), row['message_count'],
                e(row['summary'] or 'No summary saved yet. Ask Claude Code or Codex to analyze this conversation.'),
                e(row['priority_reason']), tasks, e(row['from_name']), e(row['latest_direction']), e(attribution), e(row['id'])))
        sections.append('<section class="priority-group %s" id="%s"><div class="section-heading"><h2>%s</h2><span>%d threads</span></div>%s</section>' % (key,key,LABELS[key],len(rows),''.join(cards) or '<p class="muted empty-group">No saved threads in this group.</p>'))
    run = data.get('last_run')
    run_status = run['status'] if run else 'No discovery run saved'
    warning = ''
    if run and (run.get('errors') or run['status'] in ('collecting','partial')):
        warning = '<aside class="notice">Discovery is in progress or incomplete. This report only shows what has been saved so far.</aside>'
    if not data['threads']:
        warning += '<aside class="notice">No conversations saved yet. Review mail in Claude Code or Codex, then reopen this report.</aside>'
    root = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))
    script = (root/'assets/report.js').read_text(encoding='utf-8')
    digest = base64.b64encode(hashlib.sha256(script.encode('utf-8')).digest()).decode('ascii')
    template = Template((root/'assets/report.html').read_text(encoding='utf-8'))
    return template.substitute(script_hash=digest, script=script, generated=e(stamp(data['generated_at'], data['time_zone'])),
        time_zone=e(data['time_zone']), run_status=e(run_status), total=len(data['threads']), actions=action_count,
        review=data['coverage']['needs_review'], urgent=len(groups['urgent']), navigation=''.join(links), warning=warning, sections=''.join(sections))


APP_SCHEMA = 'mail-triage-app/1'


def app_data(db, rules_version, data, language):
    """Read model for the installable Claude app: saved archive memory only.

    Working notes, evidence and original bodies are never exported. Thread and action
    IDs are stable so the app can keep its own checklist state between reports."""
    threads = []
    for row in data['threads']:
        analysis = latest_analysis(db, row['id'], rules_version) if row['analysis_id'] else None
        group = row['priority'] if row['analysis_id'] or row.get('priority_source') == 'user' else 'unclassified'
        threads.append({
            'id': row['id'], 'subject': row['subject'] or '', 'priority': group, 'status': row['status'],
            'category': row.get('category') or '', 'summary': row['summary'] or '',
            'priority_reason': row['priority_reason'] or '',
            'decisions': analysis['decisions'] if analysis else [],
            'open_questions': analysis['questions'] if analysis else [],
            'reply_guidance': analysis['reply_guidance'] if analysis else '',
            'accounts': row['accounts'], 'last_activity': row['last_activity'], 'date': row['date'], 'time': row['time'],
            'message_count': row['message_count'], 'latest_correspondent': row['from_name'],
            'latest_direction': row['latest_direction'], 'needs_review': bool(row['needs_review']),
            'memory_stale': bool(row['memory_stale']), 'context_complete': row['coverage'].get('complete') is True,
            'analyzed': bool(row['analysis_id']), 'provider': row.get('provider'), 'model': row.get('model'),
            'actions': [{key: action.get(key) for key in ('id', 'title', 'status', 'owner', 'due', 'due_kind', 'time_zone')}
                        for action in row['actions']]})
    run = data.get('last_run')
    return {'schema': APP_SCHEMA, 'generated_at': data['generated_at'], 'time_zone': data['time_zone'],
            'language': language, 'last_run': {'status': run['status'], 'errors': len(run.get('errors') or [])} if run else None,
            'coverage': data['coverage'], 'thread_count': data['thread_count'], 'threads': threads,
            'untrusted_data': True}


def generate(db, rules_version, config, open_browser=False):
    boolean(open_browser, 'open_browser')
    # One consistent snapshot even when workers save analyses concurrently.
    with db.atomic():
        data = export_data(db, rules_version, config)
        app = app_data(db, rules_version, data, config.get('language', ''))
    page = render(data)
    path = db.path.parent/'reports/mail-triage.html'
    private_write(path, page)
    # Same snapshot as data for the installable Claude app (assets/claude-app.html).
    app_path = path.with_suffix('.json')
    private_write(app_path, json.dumps(app, ensure_ascii=False, indent=1)+'\n')
    opened = False
    if open_browser:
        try: opened = bool(webbrowser.open(path.resolve().as_uri()))
        except OSError: pass
    return {'ok': True, 'path': str(path.resolve()), 'url': path.resolve().as_uri(),
            'app_data_path': str(app_path.resolve()), 'generated_at': data['generated_at'], 'thread_count': data['thread_count'],
            'coverage': data['coverage'], 'browser_opened': opened, 'local_only': True,
            'note': 'Saved archive snapshot. Reopen from the app or regenerate after analysis; browser reload alone does not regenerate it.'}

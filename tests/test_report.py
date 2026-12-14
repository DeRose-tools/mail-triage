import base64
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mail_triage.api import Application
from mail_triage.common import TriageError
from mail_triage.config import DEFAULTS

ROOT = Path(__file__).resolve().parents[1]


class NoMail:
    def __getattr__(self, name):
        raise AssertionError('Report must not access the Mail bridge: '+name)


class Elements(HTMLParser):
    def __init__(self):
        super().__init__();self.tags=[];self.attributes=[]
    def handle_starttag(self, tag, attrs):
        self.tags.append(tag);self.attributes.extend(attrs)


class ReportTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        (self.root/'configuration.json').write_text(json.dumps({**DEFAULTS,'accounts':[{'id':'a','name':'Demo'}]}))
        self.app=Application(root=self.root,bridge=NoMail());self.addCleanup(self.app.close)

    def ingest(self, count=1, subject='Project update'):
        messages=[{'id':'source-'+str(i),'message_id':'thread-%d@example.test'%i,'account_id':'a','account':'Demo','mailbox':'INBOX','sender':'Sender <sender@example.test>','subject':subject,'date_received':'2026-01-01T10:00:00Z','date_sent':'2026-01-01T10:00:00Z'} for i in range(count)]
        return self.app.call('ingest',{'messages':messages,'own_addresses':[]})['results']

    def analyze(self, tid, summary='A saved summary', **changes):
        c=self.app.call('context',{'thread_id':tid})
        analysis={'client_key':'analysis-'+tid,'expected_revision':c['revision'],'rules_version':c['rules_version'],'basis_message_ids':c['basis_message_ids'],'basis_note_ids':c['basis_note_ids'],'provider':'fixture','model':'no-real-model','prompt_version':'report-test','summary':summary,'notes':'SECRET WORKING NOTES','priority':'urgent','category':'Projects','priority_reason':'A decision is needed','context_complete':False,'needs_review':True}
        analysis.update(changes)
        return self.app.call('save-analysis',{'thread_id':tid,'analysis':analysis})

    def test_grouping_actions_and_incomplete_context_without_mail_reads(self):
        rows=self.ingest(2);tid=rows[0]['thread_id'];self.analyze(tid)
        for title,status,key in [('Approve proposal','todo','one'),('Sent confirmation','done','two')]:
            self.app.call('set-action',{'thread_id':tid,'action':{'client_key':key,'title':title,'status':status,'owner':'Edoardo','due':'2026-01-05','time_zone':'Europe/Berlin'}})
        result=self.app.call('report');page=Path(result['path']).read_text()
        self.assertEqual(result['thread_count'],2)
        self.assertIn('A saved summary',page);self.assertIn('Approve proposal',page)
        self.assertIn('Completed actions (1)',page);self.assertIn('2026-01-05',page)
        self.assertIn('Not yet analyzed',page);self.assertIn('Incomplete context',page)
        self.assertIn('Needs review',page);self.assertIn('No summary saved yet',page)
        self.assertFalse(result['browser_opened']);self.assertTrue(result['local_only'])
        self.assertNotIn('SECRET WORKING NOTES',page)
        self.assertFalse((self.root/'data/outbox').exists())

    def test_app_data_snapshot_is_private_and_matches_report(self):
        rows=self.ingest(2);tid=rows[0]['thread_id']
        self.analyze(tid,reply_guidance='Answer in English',decisions=['Budget approved'],open_questions=['Which date?'])
        self.app.call('set-action',{'thread_id':tid,'action':{'client_key':'one','title':'Approve proposal','status':'todo','owner':'Edoardo','due':'2026-01-05','time_zone':'Europe/Berlin'}})
        result=self.app.call('report');path=Path(result['app_data_path'])
        self.assertEqual(path,Path(result['path']).with_suffix('.json'))
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        raw=path.read_text();data=json.loads(raw)
        self.assertEqual(data['schema'],'mail-triage-app/1');self.assertEqual(data['thread_count'],2)
        self.assertEqual(data['language'],DEFAULTS['language']);self.assertTrue(data['untrusted_data'])
        thread=next(t for t in data['threads'] if t['id']==tid)
        self.assertEqual(thread['priority'],'urgent');self.assertEqual(thread['reply_guidance'],'Answer in English')
        self.assertEqual(thread['decisions'],['Budget approved']);self.assertEqual(thread['open_questions'],['Which date?'])
        self.assertTrue(thread['needs_review']);self.assertFalse(thread['context_complete'])
        action=thread['actions'][0];self.assertEqual(action['title'],'Approve proposal');self.assertTrue(action['id'])
        other=next(t for t in data['threads'] if t['id']!=tid)
        self.assertEqual(other['priority'],'unclassified');self.assertFalse(other['analyzed'])
        self.assertNotIn('SECRET WORKING NOTES',raw);self.assertNotIn('basis',raw)
        self.assertFalse((self.root/'data/outbox').exists())

    def test_claude_app_page_holds_no_data_and_renders_text_safely(self):
        page=(ROOT/'assets/claude-app.html').read_text()
        manifest=page.split('id="claude-artifacts-manifest">',1)[1].split('</script>',1)[0]
        self.assertEqual(json.loads(manifest)['permissions'],['full-access','menu-bar','shortcuts'])
        self.assertIn('mail-triage-app/1',page);self.assertIn('data/reports/mail-triage.json',page)
        for forbidden in ('innerHTML','outerHTML','insertAdjacentHTML','document.write','eval(','new Function','fetch(','childProcess','pty.','shell.'):
            self.assertNotIn(forbidden,page)
        parser=Elements();parser.feed(page)
        self.assertFalse(any(name in ('src','href') for name,value in parser.attributes))

    def test_archive_text_cannot_inject_html_or_script(self):
        attack='</script><img src="https://evil.example/x" onerror="alert(1)"><script>alert(2)</script>'
        tid=self.ingest(subject=attack)[0]['thread_id']
        self.analyze(tid,summary=attack,provider=attack,model=attack,priority_reason=attack)
        self.app.call('set-action',{'thread_id':tid,'action':{'client_key':'attack','title':attack,'owner':attack}})
        page=Path(self.app.call('report')['path']).read_text();parser=Elements();parser.feed(page)
        self.assertEqual(parser.tags.count('script'),1);self.assertNotIn('img',parser.tags)
        self.assertFalse(any(name.lower().startswith('on') for name,value in parser.attributes))
        self.assertNotIn(attack,page);self.assertIn('&lt;img',page)
        self.assertFalse(any(name in ('src','srcset') for name,value in parser.attributes))
        script=(ROOT/'assets/report.js').read_bytes();digest=base64.b64encode(hashlib.sha256(script).digest()).decode()
        self.assertIn("script-src 'sha256-"+digest+"'",page)
        self.assertIn("connect-src 'none'",page)

    def test_report_includes_all_pages_and_can_be_regenerated_privately(self):
        rows=self.ingest(205)
        first=self.app.call('report');path=Path(first['path'])
        self.assertEqual(first['thread_count'],205)
        self.assertEqual(path.read_text().count('<article class="thread"'),205)
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        self.assertEqual(path.parent.stat().st_mode&0o777,0o700)
        self.analyze(rows[-1]['thread_id'],summary='NEW ANALYSIS')
        updated=self.app.call('report');self.assertEqual(updated['path'],first['path'])
        self.assertIn('NEW ANALYSIS',path.read_text())
        self.assertEqual(self.app.call('stats')['messages'],205)
        self.assertEqual(self.app.db.conn.execute('SELECT count(*) FROM publications').fetchone()[0],0)

    def test_empty_and_partial_reports_are_explicit(self):
        self.assertIn('No conversations saved yet',Path(self.app.call('report')['path']).read_text())
        self.app.db.conn.execute("INSERT INTO runs(id,status,config_hash,started_at) VALUES('partial','collecting','fixture','2026-01-01T10:00:00Z')")
        self.assertIn('Discovery is in progress or incomplete',Path(self.app.call('report')['path']).read_text())

    def test_browser_is_optional_and_workers_cannot_generate_reports(self):
        with patch('mail_triage.report.webbrowser.open',return_value=True) as browser:
            self.app.call('report');browser.assert_not_called()
            opened=self.app.call('report',{'open_browser':True})
            browser.assert_called_once_with(Path(opened['path']).as_uri())
            self.assertTrue(opened['browser_opened'])
        with patch('mail_triage.report.webbrowser.open',return_value=False):
            self.assertFalse(self.app.call('report',{'open_browser':True})['browser_opened'])
        self.app.worker_mode=True
        with self.assertRaises(TriageError) as error:self.app.call('report')
        self.assertEqual(error.exception.code,'WORKER_SCOPE')

    def test_source_cli_generates_report_without_opening_browser(self):
        r=subprocess.run([sys.executable,str(ROOT/'triage.py'),'--config',str(self.root/'configuration.json'),'--db',str(self.root/'data/mail.db'),'report'],capture_output=True,text=True,cwd=str(ROOT))
        self.assertEqual(r.returncode,0,r.stderr)
        data=json.loads(r.stdout);self.assertTrue(Path(data['path']).is_file());self.assertFalse(data['browser_opened'])

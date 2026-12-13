import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mail_triage.api import Application
from mail_triage.bridge import MailBridge
from mail_triage.common import TriageError, dumps, fingerprint, now, parse_time
from mail_triage.config import DEFAULTS, import_markdown
from mail_triage.service import Service
from mail_triage.storage import Archive


def message(identifier='source-a', rfc='first@example.test', sender='person@example.test', account='a', mailbox='INBOX', refs=(), sent='2020-01-01T10:00:00Z', body='PRIVATE RAW BODY DO NOT STORE'):
    return {'id': identifier, 'message_id': rfc, 'account_id': account, 'account': account.upper(), 'mailbox': mailbox,
            'sender': sender, 'subject': 'Project', 'date_received': sent, 'date_sent': sent,
            'to': ['me@example.test'], 'cc': [], 'references': list(refs), 'in_reply_to': [],
            'body': body, 'body_characters': len(body), 'body_truncated': False}


class FakeBridge:
    def __init__(self):
        self.messages = [message(), message('source-b', 'reply@example.test', 'me@example.test', mailbox='Sent', refs=['first@example.test'], sent='2020-01-01T11:00:00Z')]
        self.calls = []; self.fail_search = False; self.limit_scan = False; self.bad_cursor = False; self.truncate = False; self.draft_failure = False

    def call(self, command, arguments=(), draft=False):
        self.calls.append((command, list(arguments), draft))
        if command == 'accounts': return {'ok': True, 'accounts': [{'id': a, 'name': a.upper(), 'email_addresses': ['me@example.test']} for a in ['a', 'b']]}
        if command == 'mailboxes': return {'ok': True, 'mailboxes': [{'account_id': a, 'account': a.upper(), 'path': p} for a in ['a', 'b'] for p in ['INBOX', 'Sent', 'Archive', 'Drafts', 'Trash']]}
        if command == 'draft-create':
            if self.draft_failure: raise TriageError('BRIDGE_TIMEOUT', 'Simulated timeout')
            return {'ok': True, 'draft': {'id': 'draft-1', 'state': 'editable'}}
        raise AssertionError(command)

    def resolve_accounts(self, config):
        # Exercise the actual folder/owner scope resolver without native Mail.
        class Resolver(MailBridge):
            def call(inner, *args, **kwargs): return self.call(*args, **kwargs)
        return Resolver().resolve_accounts(config)

    def search(self, account, since, offset, config):
        self.calls.append(('search', [account['id'], offset], False))
        if self.fail_search: raise TriageError('BRIDGE_UNAVAILABLE', 'Offline')
        rows = [copy.deepcopy(m) for m in self.messages if m['account_id'] == account['id'] and m['mailbox'] in account['mailboxes'] and parse_time(m['date_received']) >= parse_time(since)]
        rows.sort(key=lambda m: (m['date_received'], m['id']), reverse=True)
        page = rows[offset:offset+config['page_size']]
        # Search metadata does not include RFC reply references or bodies.
        for m in page:
            for k in ['body', 'body_characters', 'body_truncated']: m.pop(k)
            m['references'] = []; m['in_reply_to'] = []
        nxt = offset if self.bad_cursor else (offset+len(page) if offset+len(page) < len(rows) else None)
        return {'ok': True, 'messages': page, 'scan_limited': self.limit_scan, 'next_offset': nxt, 'has_more': nxt is not None, 'complete': nxt is None and offset == 0}

    def thread(self, seed_id, account, offset, config):
        self.calls.append(('thread', [seed_id, account['id'], offset], False))
        seed = next(m for m in self.messages if m['id'] == seed_id)
        found = [seed]; known = {seed['message_id'], *seed['references'], *seed['in_reply_to']}
        changed = True
        while changed:
            changed = False
            for m in self.messages:
                if m['account_id'] != account['id'] or m['mailbox'] not in account['context_mailboxes']: continue
                if m in found: continue
                links = {m['message_id'], *m['references'], *m['in_reply_to']}
                if links & known:
                    found.append(m); known |= links; changed = True
        found = sorted(found, key=lambda m: (m['date_sent'], m['id']))
        page = copy.deepcopy(found[offset:offset+config['page_size']])
        if self.truncate:
            for m in page: m['body'] = m['body'][:4]; m['body_truncated'] = True
        nxt = offset+len(page) if offset+len(page) < len(found) else None
        return {'ok': True, 'messages': page, 'scan_limited': self.limit_scan, 'next_offset': nxt, 'has_more': nxt is not None, 'warnings': []}


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = {**DEFAULTS, 'accounts': [{'id': 'a', 'name': 'A', 'email_addresses': ['me@example.test'], 'mailboxes': None, 'context_mailboxes': None, 'folder_roles': {}}],
                  'initial_days': 36500, 'page_size': 1}
        self.config_path = self.root/'configuration.json'; self.config_path.write_text(json.dumps(config))
        self.bridge = FakeBridge()
        self.app = Application(root=self.root, bridge=self.bridge)
        self.addCleanup(self.app.close)

    def call(self, operation, **args): return self.app.call(operation, args)
    def ingest(self, messages):
        from mail_triage.service import MESSAGE_KEYS
        return self.call('ingest', messages=[{k:v for k,v in m.items() if k in MESSAGE_KEYS} for m in messages], own_addresses=['me@example.test'])
    def setup_context(self):
        result = self.call('sync')
        identifier = result['pending_threads'][0]
        return self.call('refresh-thread', thread_id=identifier), result
    def analysis(self, c, **changes):
        value = {'expected_revision': c['revision'], 'client_key': str(uuid.uuid4()), 'provider': 'anthropic', 'model': 'test-claude', 'prompt_version': '2', 'rules_version': c['rules_version'],
                 'basis_message_ids': c['basis_message_ids'], 'basis_note_ids':c['basis_note_ids'], 'summary': 'Request received; an answer was sent.', 'notes': 'Model working notes, not source facts.',
                 'decisions': ['Agreed next step'], 'open_questions': ['Need final confirmation'], 'reply_guidance': 'Ask for confirmation.',
                 'priority': 'important', 'category': 'Projects', 'priority_reason': 'Explicit pending confirmation', 'context_complete': True, 'needs_review': False, 'intent': 'reply_sent', 'status': 'waiting'}
        value.update(changes); return value

    def test_configured_initial_days_filters_discovery_and_preserves_checkpoints(self):
        config=json.loads(self.config_path.read_text());config['initial_days']=3
        self.config_path.write_text(json.dumps(config))
        recent=now();old=(parse_time(recent)-timedelta(days=10)).isoformat()
        self.bridge.messages=[message(sent=recent),message('old','old@example.test',sent=old)]
        run=self.call('sync')
        scope=run['scopes'][0]
        self.assertEqual(parse_time(scope['until_at'])-parse_time(scope['since_at']),timedelta(days=3))
        self.assertEqual(self.call('stats')['messages'],1)
        # Later syncs remain incremental; changing the initial window does not
        # rewind checkpoints or silently restart an existing run.
        config['initial_days']=1;self.config_path.write_text(json.dumps(config))
        later=self.call('sync')
        self.assertEqual(parse_time(later['scopes'][0]['since_at']),parse_time(scope['until_at'])-timedelta(hours=config['overlap_hours']))
        with self.assertRaises(TriageError) as error:self.call('sync',run_id=run['run']['id'])
        self.assertEqual(error.exception.code,'CONFLICT')

    def test_bidirectional_intake_and_thread_grouping(self):
        c, run = self.setup_context()
        self.assertEqual(self.call('stats')['threads'], 1)
        self.assertEqual({m['direction'] for m in c['messages']}, {'incoming', 'outgoing'})
        self.assertTrue(c['fresh_context_complete'])
        self.assertEqual(len(c['fresh_bodies']), 2)
        self.assertTrue(any(l['delivery_state']=='sent' for m in c['messages'] for l in m['locations']))
        old_ids = run['pending_threads']
        self.assertEqual({self.app.db.thread_id(i) for i in old_ids}, {c['thread']['id']})

    def test_persistent_memory_multiple_llms_and_manual_notes(self):
        c, _ = self.setup_context(); tid=c['thread']['id']
        first = self.call('save-analysis', thread_id=tid, analysis=self.analysis(c))
        self.call('add-note', thread_id=tid, body='User correction must survive', origin='user', client_key='manual-1')
        later = self.call('context', thread_id=tid)
        self.assertEqual(later['memory']['provider'], 'anthropic'); self.assertTrue(later['memory_stale'])
        self.call('save-analysis', thread_id=tid, analysis=self.analysis(later, provider='openai', model='test-gpt', summary='Updated summary'))
        latest=self.call('context', thread_id=tid)
        self.assertEqual(latest['memory']['provider'], 'openai')
        self.assertEqual(len(latest['analysis_history']), 2)
        self.assertEqual(latest['manual_notes'][0]['body'], 'User correction must survive')
        self.assertNotIn('PRIVATE RAW BODY DO NOT STORE', '\n'.join(self.app.db.conn.iterdump()))

    def test_new_incoming_and_sent_messages_stale_memory_without_erasing_it(self):
        c,_=self.setup_context();tid=c['thread']['id']
        self.call('save-analysis', thread_id=tid, analysis=self.analysis(c))
        self.call('set-state', thread_id=tid, status='done', priority='low')
        new=message('third','new@example.test',refs=['reply@example.test'],sent='2020-01-01T12:00:00Z')
        self.bridge.messages.append(new); self.ingest([new])
        after=self.call('context',thread_id=tid)
        self.assertTrue(after['memory_stale']); self.assertEqual(after['memory']['summary'], c.get('summary','Request received; an answer was sent.'))
        self.assertEqual(after['thread']['status'], 'done');self.assertEqual(after['thread']['suggested_status'], 'todo')
        self.assertTrue(self.call('list',needs_review=True)['threads'])
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(after,priority='urgent',status='todo',intent='request',context_complete=False))
        self.assertEqual(self.call('context',thread_id=tid)['thread']['priority'], 'low')

    def test_header_graph_missing_parent_subject_and_cross_account_closure(self):
        self.bridge.messages=[message('a1','a1@x',refs=['missing@x']), message('unrelated','u@x',sent='2020-01-01T09:00:00Z'),
                              message('b1','b1@x','me@example.test',account='b',mailbox='Sent',refs=['a1@x']), message('a2','a2@x',refs=['b1@x'],sent='2020-01-01T12:00:00Z')]
        cfg=json.loads(self.config_path.read_text());cfg['accounts'].append({'id':'b','name':'B'});self.config_path.write_text(json.dumps(cfg))
        run=self.call('sync'); seed=next(r['thread_id'] for r in self.app.db.conn.execute("SELECT thread_id FROM messages WHERE rfc_id='a1@x'"))
        c=self.call('refresh-thread',thread_id=seed)
        self.assertEqual({m['rfc_id'] for m in c['messages']}, {'a1@x','a2@x','b1@x'})
        self.assertFalse(c['fresh_context_complete']);self.assertIn('missing@x', c['thread']['coverage']['missing_message_ids'])
        self.assertEqual(self.call('stats')['threads'],2)

    def test_same_rfc_across_accounts_keeps_locations_without_overwrite(self):
        first=message();copy_m=message('copy',account='b',mailbox='Archive',sent=first['date_sent'])
        self.app.db.ingest([{k:v for k,v in m.items() if k not in ('body','body_characters','body_truncated')} for m in [first,copy_m]], ['me@example.test'])
        self.assertEqual(self.call('stats')['messages'],1)
        c=self.call('context',thread_id=first['message_id'])
        self.assertEqual({l['account_id'] for l in c['messages'][0]['locations']},{'a','b'})

    def test_same_rfc_conflicting_metadata_not_silently_overwritten(self):
        first=message();second=message('collision',sender='different@example.test')
        self.app.db.ingest([{k:v for k,v in m.items() if k not in ('body','body_characters','body_truncated')} for m in [first,second]], ['me@example.test'])
        self.assertEqual(self.call('stats')['messages'],2)
        self.assertEqual(self.app.db.conn.execute("SELECT COUNT(*) FROM events WHERE kind='rfc_id_collision'").fetchone()[0],1)

    def test_search_does_not_erase_learned_header_links(self):
        c,_=self.setup_context();tid=c['thread']['id'];rev=c['revision']
        self.call('sync')
        after=self.call('context',thread_id=tid)
        self.assertEqual(after['revision'],rev)
        self.assertEqual(self.call('stats')['threads'],1)

    def test_incomplete_scan_and_resume_dont_advance_checkpoint(self):
        self.bridge.limit_scan=True
        result=self.call('sync');rid=result['run']['id']
        self.assertEqual(result['run']['status'],'partial')
        self.assertEqual(self.app.db.conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0],0)
        self.bridge.limit_scan=False
        complete=self.call('sync',run_id=rid)
        self.assertEqual(complete['scopes'][0]['status'],'complete')
        self.assertEqual(self.call('stats')['messages'],2)
        self.assertEqual(self.app.db.conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0],1)

    def test_live_page_cursor_failure_is_not_empty_success(self):
        self.bridge.bad_cursor=True
        result=self.call('sync')
        self.assertTrue(result['run']['errors'])
        self.assertEqual(self.app.db.conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0],0)

    def test_overlapping_incremental_discovery_skips_no_backlog(self):
        self.bridge.messages=[message('s'+str(i),'m%d@x'%i,sent=(datetime(2020,1,1,10,tzinfo=timezone.utc)+timedelta(days=i)).isoformat()) for i in range(35)]
        result=self.call('sync')
        self.assertEqual(self.call('stats')['messages'],35)
        self.assertEqual(result['scopes'][0]['pages'],35)
        self.assertEqual(result['scopes'][0]['status'],'complete')

    def test_scoped_context_does_not_read_other_accounts_or_drafts(self):
        self.bridge.messages += [message('private','private@x',account='b'), message('unsent','draft@x',mailbox='Drafts')]
        c,_=self.setup_context()
        self.assertEqual({m['rfc_id'] for m in c['messages']},{'first@example.test','reply@example.test'})
        self.assertTrue(all(call[1][1]=='a' for call in self.bridge.calls if call[0]=='thread'))

    def test_reused_bridge_locator_preserves_original_email(self):
        self.ingest([message()])
        original=self.call('context',thread_id='first@example.test')['messages'][0]['id']
        self.ingest([message(rfc='different@x',sender='other@x',sent='2020-02-01T10:00:00Z')])
        self.assertEqual(self.call('stats')['messages'],2)
        self.assertEqual(self.call('context',thread_id=original)['messages'][0]['rfc_id'],'first@example.test')

    def test_manual_note_revision_conflict_and_note_pages(self):
        c,_=self.setup_context();tid=c['thread']['id']
        for i in range(3):self.call('add-note',thread_id=tid,body='Manual '+str(i),client_key='note'+str(i))
        after=self.call('context',thread_id=tid,note_limit=1)
        self.assertEqual(len(after['manual_notes']),1);self.assertEqual(after['next_note_offset'],1)
        self.assertFalse(after['notes_complete_in_response']);self.assertEqual(len(after['basis_note_ids']),3)
        with self.assertRaises(TriageError):self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))
        incomplete=self.analysis(after,basis_note_ids=[])
        self.assertTrue(self.call('save-analysis',thread_id=tid,analysis=incomplete)['needs_review'])

    def test_action_partial_update_preserves_deadline_and_rolls_back_bad_analysis(self):
        c,_=self.setup_context();tid=c['thread']['id'];evidence=c['basis_message_ids'][:1]
        action={'client_key':'task','title':'Action','due':'2027-01-10','evidence':evidence}
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(c,actions=[action]))
        self.call('set-action',thread_id=tid,action={'client_key':'task','title':'Renamed','status':'done'})
        updated=self.call('context',thread_id=tid)['actions'][0]
        self.assertEqual(updated['due'],'2027-01-10');self.assertEqual(updated['evidence'],evidence)
        count=self.app.db.conn.execute('SELECT COUNT(*) FROM analyses').fetchone()[0]
        with self.assertRaises(TriageError):self.call('save-analysis',thread_id=tid,analysis=self.analysis(c,actions=[{'client_key':'invalid','title':'No evidence'}]))
        self.assertEqual(self.app.db.conn.execute('SELECT COUNT(*) FROM analyses').fetchone()[0],count)

    def test_queued_message_becoming_sent_invalidates_memory(self):
        c,_=self.setup_context();tid=c['thread']['id']
        queued=message('queued','queued@x','me@example.test',mailbox='Outbox',refs=['first@example.test'])
        metadata={k:v for k,v in queued.items() if not k.startswith('body')}
        self.app.db.ingest([metadata],['me@example.test'],{('a','Outbox'):'outbox'})
        before=self.call('context',thread_id=tid)
        metadata['mailbox']='Sent'
        self.app.db.ingest([metadata],['me@example.test'],{('a','Sent'):'sent'})
        after=self.call('context',thread_id=tid)
        self.assertGreater(after['revision'],before['revision'])
        self.assertEqual(after['thread']['suggested_status'],'waiting')
        self.assertTrue(any(l['delivery_state']=='sent' for m in after['messages'] for l in m['locations']))

    def test_alternative_ingest_obeys_folder_scope_and_delivery_roles(self):
        metadata={k:v for k,v in message(sender='me@example.test',mailbox='Sent').items() if not k.startswith('body')}
        self.call('ingest',messages=[metadata],own_addresses=['me@example.test'])
        context=self.call('context',thread_id=metadata['message_id'])
        self.assertEqual(context['messages'][0]['locations'][0]['delivery_state'],'sent')
        with self.assertRaises(TriageError):self.call('ingest',messages=[{**metadata,'mailbox':'Drafts'}],own_addresses=['me@example.test'])

    def test_analysis_revision_rules_and_idempotency(self):
        c,_=self.setup_context();tid=c['thread']['id'];p=self.analysis(c)
        one=self.call('save-analysis',thread_id=tid,analysis=p)
        two=self.call('save-analysis',thread_id=tid,analysis=p)
        self.assertTrue(two['replayed']);self.assertEqual(one['analysis_id'],two['analysis_id'])
        with self.assertRaises(TriageError): self.call('save-analysis',thread_id=tid,analysis={**p,'summary':'different'})
        self.ingest([message('new','new@x',refs=['first@example.test'],sent='2020-01-02T10:00:00Z')])
        with self.assertRaises(TriageError) as error:self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))
        self.assertEqual(error.exception.code,'CONFLICT')
        self.assertTrue(self.call('save-analysis',thread_id=tid,analysis=p)['stale'])

    def test_actions_user_corrections_and_evidence_validation(self):
        c,_=self.setup_context();tid=c['thread']['id'];evidence=c['basis_message_ids'][:1]
        action={'client_key':'task-1','title':'Confirm','evidence':evidence,'due':'2026-12-20','time_zone':'Europe/Berlin'}
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(c,actions=[action]))
        row=self.call('context',thread_id=tid)['actions'][0]
        self.call('set-action',thread_id=tid,action={**action,'id':row['id'],'status':'done','title':'User title'})
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(c,actions=[{**action,'title':'Model overwrite'}]))
        updated=self.call('context',thread_id=tid)['actions'][0]
        self.assertEqual(updated['status'],'done');self.assertEqual(updated['title'],'User title')
        self.assertEqual(updated['due_kind'],'date')
        before=self.app.db.conn.execute('SELECT COUNT(*) FROM analyses').fetchone()[0]
        with self.assertRaises(TriageError):self.call('save-analysis',thread_id=tid,analysis=self.analysis(c,evidence=['foreign-message']))
        self.assertEqual(before,self.app.db.conn.execute('SELECT COUNT(*) FROM analyses').fetchone()[0])

    def test_rules_and_profile_revisions_invalidate_memory(self):
        c,_=self.setup_context();tid=c['thread']['id']
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))
        self.call('save-rule',rule={'description':'Important sender','conditions':{'sender':'person@example.test'},'priority':'urgent'})
        after=self.call('context',thread_id=tid);self.assertTrue(after['memory_stale'])
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(after))
        self.assertEqual(self.call('context',thread_id=tid)['thread']['priority'],'urgent')
        with self.assertRaises(TriageError):self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))

    def test_partial_body_context_forces_review_even_if_model_claims_complete(self):
        self.bridge.truncate=True
        c,_=self.setup_context();tid=c['thread']['id'];self.assertFalse(c['fresh_context_complete'])
        result=self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))
        self.assertFalse(result['context_complete']);self.assertTrue(result['needs_review'])
        self.assertEqual(self.call('context',thread_id=tid)['thread']['status'],'todo')

    def test_new_sent_update_marks_memory_stale_and_draft_rechecks_revision(self):
        c,_=self.setup_context();tid=c['thread']['id']
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))
        self.bridge.messages.append(message('outgoing-new','sent-new@x','me@example.test',mailbox='Sent',refs=['reply@example.test'],sent='2020-01-02T10:00:00Z'))
        with self.assertRaises(TriageError) as error:self.call('reply-draft',thread_id=tid,body='Old reply',client_key='stale',expected_revision=c['revision'])
        self.assertEqual(error.exception.code,'CONFLICT')
        self.assertTrue(self.call('context',thread_id=tid)['memory_stale'])
        self.assertFalse(any(c[0]=='draft-create' for c in self.bridge.calls))

    def test_publication_retry_immutable_and_old_dashboard_compatible(self):
        c,_=self.setup_context();tid=c['thread']['id']
        self.call('save-analysis',thread_id=tid,analysis=self.analysis(c))
        snapshot=self.call('snapshot');pub=snapshot['publication'];path=Path(snapshot['path'])
        data=json.loads(path.read_text());self.assertEqual(data['schema_version'],2)
        self.assertIn('locations',data['threads'][0]);self.assertIn('coverage',data['threads'][0])
        self.assertNotIn('Model working notes',path.read_text())
        self.call('publication',publication_id=pub['id'],content_hash=pub['content_hash'],state='failed',error='Upload offline')
        self.call('set-state',thread_id=tid,status='done')
        retry=self.call('snapshot',publication_id=pub['id'])
        self.assertEqual(retry['publication']['content_hash'],pub['content_hash']);self.assertTrue(retry['replayed'])
        self.call('publication',publication_id=pub['id'],content_hash=pub['content_hash'],state='published',reference='artifact:test-version')
        legacy=self.call('export',legacy=True)
        self.assertIsInstance(legacy,list);self.assertIn('summary',legacy[0]);self.assertIn('accounts',legacy[0])
        self.assertEqual(path.stat().st_mode & 0o777,0o600)

    def test_reply_draft_is_native_idempotent_and_cannot_send(self):
        c,_=self.setup_context();tid=c['thread']['id']
        args={'thread_id':tid,'body':'Thanks','expected_revision':c['revision'],'client_key':'draft-key'}
        draft=self.call('reply-draft',**args)
        self.assertEqual(draft['draft']['state'],'editable')
        self.assertTrue(self.call('reply-draft',**args)['replayed'])
        calls=[c for c in self.bridge.calls if c[0]=='draft-create'];self.assertEqual(len(calls),1)
        self.assertNotIn('--force',calls[0][1]);self.assertTrue(calls[0][2])
        self.bridge.draft_failure=True
        with self.assertRaises(TriageError):self.call('reply-draft',**{**args,'client_key':'uncertain'})
        self.bridge.draft_failure=False
        with self.assertRaises(TriageError) as error:self.call('reply-draft',**{**args,'client_key':'uncertain'})
        self.assertEqual(error.exception.code,'UNCERTAIN_DRAFT')

    def test_validation_atomicity_shell_parity_and_timestamp_offsets(self):
        valid={'mid':'legacy@x','account':'A','received':'2026-12-11T12:00:00+02:00','from_name':'Person','subject':'X','category':'Project','priority':'normal','summary':'Summary','action':'None'}
        with self.assertRaises(TriageError): self.call('add',rows=[valid,{'mid':'bad'}])
        self.assertEqual(self.call('stats')['messages'],0)
        env={**os.environ,'MAIL_TRIAGE_DB':str(self.root/'shell.db'),'MAIL_TRIAGE_CONFIG':str(self.config_path)}
        for executable in (['python3',str(ROOT/'triage.py')],['bash',str(ROOT/'triage.sh')]):
            result=subprocess.run(executable+['add'],input=json.dumps({'subject':'missing id'}),env=env,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
        self.call('add',rows=valid)
        self.assertEqual(self.app.db.conn.execute('SELECT received FROM messages').fetchone()[0],'2026-12-11T10:00:00.000000Z')
        with self.assertRaises(TriageError):parse_time('2026-02-31T10:00:00Z')
        with self.assertRaises(TriageError):parse_time('2026-03-29T02:30:00','Europe/Berlin')

    def test_mcp_provider_neutral_context_and_schema_validation(self):
        c,_=self.setup_context();tid=c['thread']['id'];self.call('save-analysis',thread_id=tid,analysis=self.analysis(c,provider='local',model='any-model'))
        env={**os.environ,'MAIL_TRIAGE_DB':str(self.app.db.path),'MAIL_TRIAGE_CONFIG':str(self.config_path)}
        requests=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25'}},
                  {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                  {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'triage_context','arguments':{'thread_id':tid}}},
                  {'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'triage_threads','arguments':{'limit':True}}},
                  {'jsonrpc':'2.0','id':5,'method':'tools/call','params':{'name':'triage_export','arguments':{'legacy':True}}}]
        result=subprocess.run(['python3',str(ROOT/'triage_mcp.py')],input=''.join(json.dumps(r)+'\n' for r in requests),env=env,capture_output=True,text=True,check=True)
        out=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(out[0]['result']['serverInfo']['name'],'mail-triage')
        names={t['name'] for t in out[1]['result']['tools']};self.assertIn('triage_save_analysis',names)
        self.assertEqual(out[2]['result']['structuredContent']['memory']['model'],'any-model')
        self.assertIn('error',out[3]);self.assertNotIn('send',names)
        self.assertIsInstance(out[4]['result']['structuredContent']['rows'],list)


class MigrationTests(unittest.TestCase):
    def test_legacy_backup_history_status_and_quarantine(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'mail.db';conn=sqlite3.connect(path)
            conn.executescript("CREATE TABLE mails(mid TEXT PRIMARY KEY,account TEXT,received TEXT,from_name TEXT,subject TEXT,category TEXT,priority TEXT,summary TEXT,action TEXT,status TEXT,thread TEXT,updated TEXT);")
            conn.execute('INSERT INTO mails VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('old@x','A','2026-11-01T10:00','Person','Project','Work','important','Old LLM memory','Reply','done','old-thread','x'))
            conn.execute('INSERT INTO mails VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(None,'A','bad','Person','Broken','Work','normal','Preserve in legacy',None,'todo',None,'x'))
            conn.commit();conn.close()
            db=Archive(path,'Europe/Berlin')
            self.assertEqual(db.migration['imported'],1);self.assertEqual(db.migration['quarantined'],1)
            self.assertTrue(Path(db.migration['backup']).is_file())
            self.assertEqual(db.conn.execute('SELECT COUNT(*) FROM legacy_mails_v1').fetchone()[0],2)
            self.assertEqual(db.thread('old@x')['status'],'done')
            self.assertEqual(db.conn.execute('SELECT summary FROM analyses').fetchone()[0],'Old LLM memory')
            original=db.thread_id('old@x')
            metadata={k:v for k,v in message('native-new','old@x',sent='2026-11-01T09:00:00Z').items() if not k.startswith('body')}
            adopted=db.ingest([metadata],['me@example.test'])
            self.assertEqual(adopted[0]['thread_id'],original)
            self.assertEqual(db.conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0],1)
            self.assertEqual(db.thread(original)['status'],'done')
            self.assertEqual(db.conn.execute('SELECT summary FROM analyses').fetchone()[0],'Old LLM memory')
            db.close();second=Archive(path,'Europe/Berlin');self.assertFalse(second.migration['migrated']);second.close()


if __name__=='__main__':unittest.main()

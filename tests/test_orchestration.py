import json
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
import test_triage as fixture
from mail_triage.api import Application
from mail_triage.common import TriageError
from mail_triage.locking import mail_lock


class OrchestrationTests(unittest.TestCase):
    setUp = fixture.TriageTests.setUp
    call = fixture.TriageTests.call
    ingest = fixture.TriageTests.ingest
    setup_context = fixture.TriageTests.setup_context
    analysis = fixture.TriageTests.analysis

    def batch(self):
        c, run = self.setup_context()
        batch = self.call('work-prepare',run_id=run['run']['id'])
        assignment = self.call('work-claim',batch_id=batch['batch']['id'],worker_id='claude-1',claim_key=str(uuid.uuid4()))
        return c, batch, assignment

    def test_native_worker_context_completion_and_no_bodies_persist(self):
        c,b,a=self.batch();j=a['job'];kw={'job_id':j['id'],'lease_token':j['lease_token']}
        context=self.call('work-context',**kw)
        self.assertTrue(context['fresh_context_complete'])
        payload=self.analysis(context,client_key=context['assignment']['analysis_key'])
        done=self.call('work-complete',**kw,analysis=payload)
        self.assertEqual(done['job_state'],'done')
        self.assertTrue(self.call('work-complete',**kw,analysis=payload)['replayed'])
        with self.assertRaises(TriageError):self.call('work-complete',**kw,analysis={**payload,'summary':'different'})
        status=self.call('work-status',batch_id=b['batch']['id'])
        self.assertTrue(status['finished']);self.assertFalse(status['needs_attention'])
        self.assertNotIn('lease_token',status['jobs'][0])
        self.assertNotIn('PRIVATE RAW BODY', '\n'.join(self.app.db.conn.iterdump()))

    def test_claim_replay_global_exclusion_and_lease_takeover(self):
        c,b,a=self.batch();j=a['job'];bid=b['batch']['id']
        second=Application(root=self.root,bridge=self.bridge);self.addCleanup(second.close)
        denied=second.call('work-claim',{'batch_id':bid,'worker_id':'gpt-1','claim_key':'gpt-key'})
        self.assertIsNone(denied['job'])
        self.app.db.conn.execute("UPDATE work_jobs SET lease_until='2000-01-01T00:00:00Z' WHERE id=?",(j['id'],))
        new=second.call('work-claim',{'batch_id':bid,'worker_id':'gpt-1','claim_key':'gpt-key'})
        self.assertEqual(new['job']['id'],j['id']);self.assertNotEqual(new['job']['lease_token'],j['lease_token'])
        replay=second.call('work-claim',{'batch_id':bid,'worker_id':'gpt-1','claim_key':'gpt-key'})
        self.assertTrue(replay['replayed']);self.assertEqual(new['job'],replay['job'])
        with self.assertRaises(TriageError) as error:self.call('work-heartbeat',job_id=j['id'],lease_token=j['lease_token'])
        self.assertEqual(error.exception.code,'LEASE_LOST')

    def test_worker_scope_and_revision_conflicts(self):
        c,b,a=self.batch();j=a['job'];kw={'job_id':j['id'],'lease_token':j['lease_token']}
        worker=Application(root=self.root,bridge=self.bridge,worker_mode=True);self.addCleanup(worker.close)
        with self.assertRaises(TriageError):worker.call('sync')
        with self.assertRaises(TriageError):worker.call('save-analysis',{'thread_id':j['thread_id'],'analysis':self.analysis(c)})
        context=worker.call('work-context',{**kw,'refresh':False})
        self.call('add-note',thread_id=j['thread_id'],body='New instruction from the user')
        with self.assertRaises(TriageError) as error:worker.call('work-complete',{**kw,'analysis':self.analysis(context,client_key=a['analysis_key'])})
        self.assertEqual(error.exception.code,'CONFLICT')
        fresh=worker.call('work-context',kw)
        self.assertTrue(fresh['manual_notes'])
        self.assertEqual(self.call('work-status',batch_id=b['batch']['id'])['counts']['leased'],1)

    def test_partial_review_bounded_failure_and_fresh_retry(self):
        c,b,a=self.batch();j=a['job'];kw={'job_id':j['id'],'lease_token':j['lease_token']}
        self.bridge.truncate=True
        context=self.call('work-context',**kw)
        result=self.call('work-complete',**kw,analysis=self.analysis(context,client_key=a['analysis_key']))
        self.assertEqual(result['job_state'],'review')
        status=self.call('work-status',batch_id=b['batch']['id'])
        self.assertTrue(status['finished']);self.assertTrue(status['needs_attention'])
        retry=self.call('work-retry',job_id=j['id']);self.assertNotEqual(retry['job_id'],j['id'])
        # An explicit review retry must run even when no new message arrived.
        for i in range(3):
            a=self.call('work-claim',batch_id=b['batch']['id'],worker_id='worker',claim_key='retry'+str(i));j=a['job']
            result=self.call('work-fail',job_id=j['id'],lease_token=j['lease_token'],error='Temporarily unavailable',retryable=True)
        self.assertEqual(result['state'],'failed')

    def test_merge_cancels_duplicate_worker_and_keeps_history(self):
        run=self.call('sync');b=self.call('work-prepare',run_id=run['run']['id']);bid=b['batch']['id']
        a=self.call('work-claim',batch_id=bid,worker_id='one',claim_key='one')
        z=self.call('work-claim',batch_id=bid,worker_id='two',claim_key='two')
        self.assertIsNotNone(z['job'])
        try:self.call('work-context',job_id=a['job']['id'],lease_token=a['job']['lease_token'])
        except TriageError as error:self.assertEqual(error.code,'LEASE_LOST')
        status=self.call('work-status',batch_id=bid)
        self.assertEqual(status['counts'].get('leased'),1)
        self.assertEqual(status['counts'].get('superseded'),1)
        self.assertEqual(self.call('stats')['threads'],1)

    def test_two_connections_race_and_mail_lock(self):
        c,run=self.setup_context();b=self.call('work-prepare',run_id=run['run']['id'],max_workers=1);bid=b['batch']['id']
        barrier=threading.Barrier(2)
        def claim(i):
            app=Application(root=self.root,bridge=fixture.FakeBridge())
            try:
                barrier.wait(timeout=3)
                return app.call('work-claim',{'batch_id':bid,'worker_id':str(i),'claim_key':str(i)})
            finally:app.close()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(claim,[1,2]))
        self.assertEqual(sum(r['job'] is not None for r in results),1)
        with mail_lock(self.app.db.path):
            with self.assertRaises(TriageError) as error:self.call('refresh-thread',thread_id=c['thread']['id'])
        self.assertEqual(error.exception.code,'MAIL_BUSY')

    def test_prepare_idempotence_and_stale_backlog(self):
        c,b,a=self.batch();bid=b['batch']['id'];run_id=b['batch']['run_id']
        same=self.call('work-prepare',run_id=run_id,batch_id=bid)
        self.assertEqual(len(same['jobs']),len(b['jobs']))
        backup=self.app.db.conn.execute("SELECT value FROM meta WHERE key='orchestration_backup'").fetchone()[0]
        self.assertTrue(__import__('pathlib').Path(backup).is_file())

    def test_stale_manual_note_backlog_outside_new_discovery(self):
        c,b,a=self.batch();j=a['job'];kw={'job_id':j['id'],'lease_token':j['lease_token']}
        context=self.call('work-context',**kw)
        self.call('work-complete',**kw,analysis=self.analysis(context,client_key=a['analysis_key']))
        self.call('add-note',thread_id=j['thread_id'],body='New context on an older conversation')
        self.app.db.conn.execute("INSERT INTO runs(id,status,config_hash,started_at) VALUES('empty-run','awaiting_analysis','fixture','2026-01-01T10:00:00Z')")
        empty=self.call('work-prepare',run_id='empty-run',include_backlog=False)
        self.assertEqual(empty['jobs'],[])
        backlog=self.call('work-prepare',run_id='empty-run')
        self.assertEqual(len(backlog['jobs']),1)

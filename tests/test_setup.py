import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from mail_triage.common import TriageError
from mail_triage.installation import configure, project_files
from mail_triage.setup_gui import Wizard, make_server

INVENTORY={'accounts':[{'id':'a','name':'University','email_addresses':['me@example.test']}], 'mailboxes':[{'account_id':'a','path':'INBOX'},{'account_id':'a','path':'Sent'}]}


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.home=Path(self.tmp.name)

    def configure(self,**kwargs):
        return configure(self.home,INVENTORY,['a'],['claude-code','codex'],'English','Europe/Berlin','/Applications/Mail Triage.app/Contents/Resources/engine/mail-triage-engine',['mcp'],'/Applications/Mail Triage.app/Contents/Resources/bin/mail-bridge',**kwargs)

    def test_both_clients_no_global_edits_and_reinstall_preserves_data(self):
        globals=[self.home/'.codex/config.toml',self.home/'.claude.json']
        for p in globals:p.parent.mkdir(parents=True,exist_ok=True);p.write_text('existing personal settings')
        result=self.configure();workspace=Path(result['workspace'])
        config=json.loads((workspace/'configuration.json').read_text());self.assertEqual(config['accounts'][0]['id'],'a')
        claude=json.loads((workspace/'.mcp.json').read_text())['mcpServers']['mail_triage']
        self.assertEqual(claude['args'],['mcp']);self.assertIn('MAIL_TRIAGE_DB',claude['env'])
        self.assertIn('[mcp_servers.mail_triage]',(workspace/'.codex/config.toml').read_text())
        self.assertIn('developer_instructions = ',(workspace/'.codex/agents/mail_thread_worker.toml').read_text())
        self.assertIn('triage_work_complete',(workspace/'.claude/agents/mail_thread_worker.md').read_text())
        profile=workspace/'profiles/personal.md';profile.write_text('User-edited profile')
        data=workspace/'data';data.mkdir();(data/'private.db').write_text('private data')
        self.configure(workers=2)
        self.assertEqual(profile.read_text(),'User-edited profile');self.assertEqual((data/'private.db').read_text(),'private data')
        self.assertTrue(any((workspace.parent/'setup-backups').iterdir()))
        for p in globals:self.assertEqual(p.read_text(),'existing personal settings')
        self.assertEqual((workspace/'configuration.json').stat().st_mode&0o777,0o600)

    def test_manual_project_edits_and_invalid_inputs_are_not_overwritten(self):
        result=self.configure();workspace=Path(result['workspace']);agent=workspace/'AGENTS.md';agent.write_text('Custom supervisor rules')
        with self.assertRaises(TriageError) as error:self.configure()
        self.assertEqual(error.exception.code,'PROJECT_CONFLICT');self.assertEqual(agent.read_text(),'Custom supervisor rules')
        with self.assertRaises(TriageError):configure(self.home,INVENTORY,['outside'],['codex'],'English','Europe/Berlin','x',[],'y')

    def test_loopback_token_origin_host_validation_and_setup_flow(self):
        wizard=Wizard(home=self.home);wizard.inventory=INVENTORY
        server=make_server(wizard);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        url='http://127.0.0.1:%d'%server.server_port
        with self.assertRaises(urllib.error.HTTPError):urllib.request.urlopen(url+'/',timeout=2)
        page=urllib.request.urlopen(url+'/?token='+wizard.token,timeout=2).read().decode()
        self.assertIn('Find my mail accounts',page);self.assertNotIn('__NONCE__',page)
        payload=json.dumps({'selected_ids':['a'],'clients':['codex'],'language':'English','time_zone':'Europe/Berlin','initial_days':3}).encode()
        for headers in ({'Content-Type':'application/json'}, {'Content-Type':'application/json','X-Setup-Token':wizard.token,'Origin':'https://evil.example'}):
            with self.assertRaises(urllib.error.HTTPError):urllib.request.urlopen(urllib.request.Request(url+'/api/install',data=payload,headers=headers),timeout=2)
        headers={'Content-Type':'application/json','X-Setup-Token':wizard.token,'Origin':url}
        result=json.loads(urllib.request.urlopen(urllib.request.Request(url+'/api/install',data=payload,headers=headers),timeout=2).read())
        self.assertTrue(result['ok']);self.assertTrue(Path(result['workspace']).is_dir())
        self.assertEqual(result['initial_days'],3)
        self.assertEqual(json.loads((Path(result['workspace'])/'configuration.json').read_text())['initial_days'],3)
        with patch('mail_triage.report.webbrowser.open',return_value=True):
            report=json.loads(urllib.request.urlopen(urllib.request.Request(url+'/api/report',data=b'{}',headers=headers),timeout=2).read())
        self.assertTrue(report['browser_opened']);self.assertEqual(report['thread_count'],0)
        self.assertTrue(Path(report['path']).is_file())

    def test_generated_paths_are_quoted_and_worker_inherits_model(self):
        files=project_files(self.home/'Folder "quoted"','/Applications/Some App/engine',['mcp'],'/path with spaces/mail-bridge',['codex','claude-code'])
        json.loads(files['.mcp.json'])
        self.assertIn('\\"quoted\\"',files['.codex/config.toml'])
        self.assertNotIn('\nmodel =',files['.codex/agents/mail_thread_worker.toml'])
        self.assertNotIn('bypassPermissions',''.join(files.values()))

    def test_setup_rollback_after_partial_write(self):
        result=self.configure();workspace=Path(result['workspace'])
        original=(workspace/'configuration.json').read_text()
        import mail_triage.installation as install
        real=install.private_write;triggered=[]
        def fail_once(path,content):
            if Path(path)==workspace/'.codex/config.toml' and not triggered:
                triggered.append(True);raise OSError('simulated disk failure')
            return real(path,content)
        with patch.object(install,'private_write',side_effect=fail_once):
            with self.assertRaises(OSError):self.configure(workers=2)
        self.assertEqual((workspace/'configuration.json').read_text(),original)
        self.configure(workers=2)

    def test_manifest_cannot_target_files_outside_generated_project(self):
        result=self.configure();workspace=Path(result['workspace']);manifest=workspace/'setup-state.json'
        value=json.loads(manifest.read_text());value['managed_hashes']['../../outside']='malicious';manifest.write_text(json.dumps(value))
        with self.assertRaises(TriageError):self.configure()
        self.assertFalse((workspace.parent.parent/'outside').exists())

    def test_skill_upgrade_from_workspace_without_skills(self):
        workspace=Path(self.configure()['workspace'])
        manifest=workspace/'setup-state.json';state=json.loads(manifest.read_text())
        for name in list(state['managed_hashes']):
            if '/skills/' in name:
                (workspace/name).unlink();del state['managed_hashes'][name]
        manifest.write_text(json.dumps(state))
        self.configure()
        source=Path(__file__).resolve().parents[1]/'skills/mail-triage'
        for directory in ('.claude/skills/mail-triage','.agents/skills/mail-triage'):
            for name in ('SKILL.md','agents/openai.yaml'):
                self.assertEqual((workspace/directory/name).read_text(),(source/name).read_text())
        self.assertIn('$mail-triage',(workspace/'START-HERE.md').read_text())
        self.assertFalse((self.home/'.agents/skills/mail-triage').exists())
        self.assertFalse((self.home/'.claude/skills/mail-triage').exists())

    def test_modified_skill_is_preserved_and_update_refused(self):
        workspace=Path(self.configure()['workspace'])
        skill=workspace/'.agents/skills/mail-triage/SKILL.md'
        skill.write_text('Personal skill changes')
        with self.assertRaises(TriageError) as error:self.configure()
        self.assertEqual(error.exception.code,'PROJECT_CONFLICT')
        self.assertEqual(skill.read_text(),'Personal skill changes')

    def test_client_switch_removes_only_managed_skill_files(self):
        workspace=Path(self.configure()['workspace'])
        personal=workspace/'.claude/skills/personal/SKILL.md'
        personal.parent.mkdir(parents=True);personal.write_text('User skill')
        configure(self.home,INVENTORY,['a'],['codex'],'English','Europe/Berlin','engine',['mcp'],'bridge')
        self.assertFalse((workspace/'.claude/skills/mail-triage/SKILL.md').exists())
        self.assertTrue((workspace/'.agents/skills/mail-triage/SKILL.md').exists())
        self.assertEqual(personal.read_text(),'User skill')

    def test_initial_days_persisted_with_compatible_default_and_update(self):
        workspace=Path(self.configure()['workspace'])
        self.assertEqual(json.loads((workspace/'configuration.json').read_text())['initial_days'],30)
        self.configure(initial_days=3)
        self.assertEqual(json.loads((workspace/'configuration.json').read_text())['initial_days'],3)
        self.configure(initial_days=7)
        self.assertEqual(json.loads((workspace/'configuration.json').read_text())['initial_days'],7)

    def test_invalid_initial_days_do_not_change_existing_configuration(self):
        workspace=Path(self.configure(initial_days=3)['workspace'])
        original=(workspace/'configuration.json').read_bytes()
        for value in (0,-1,36501,True,1.5,'7',None):
            with self.subTest(value=value):
                with self.assertRaises(TriageError):self.configure(initial_days=value)
                self.assertEqual((workspace/'configuration.json').read_bytes(),original)

    def test_setup_includes_companion_template_and_preserves_personal_edits(self):
        workspace=Path(self.configure()['workspace'])
        template=workspace/'assets/claude-app.html'
        self.assertEqual(template.read_bytes(),(Path(__file__).resolve().parents[1]/'assets/claude-app.html').read_bytes())
        self.assertEqual(template.stat().st_mode&0o777,0o600)
        template.write_text('Personal companion changes')
        with self.assertRaises(TriageError) as error:self.configure()
        self.assertEqual(error.exception.code,'PROJECT_CONFLICT')
        self.assertEqual(template.read_text(),'Personal companion changes')

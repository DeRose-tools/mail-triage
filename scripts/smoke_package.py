#!/usr/bin/env python3
"""Exercise the frozen installer/MCP with fake accounts in a temporary home."""
import argparse
import json
import os
import sqlite3
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--app',required=True);args=parser.parse_args()
    app=Path(args.app).resolve();engine=app/'Contents/Resources/engine/mail-triage-engine'
    with tempfile.TemporaryDirectory(prefix='mail-triage-smoke-') as tmp:
        home=(Path(tmp)/'home').resolve();home.mkdir();bridge=Path(tmp)/'fixture-bridge'
        accounts={'ok':True,'accounts':[{'id':'demo','name':'Demo University','email_addresses':['me@example.test'],'enabled':True}]}
        folders={'ok':True,'mailboxes':[{'account_id':'demo','path':'INBOX'},{'account_id':'demo','path':'Sent'}]}
        bridge.write_text("#!/bin/sh\ncase \"$1\" in\naccounts) printf '%s\\n' '"+json.dumps(accounts)+"' ;;\nmailboxes) printf '%s\\n' '"+json.dumps(folders)+"' ;;\n*) exit 7 ;;\nesac\n");bridge.chmod(0o755)
        setup=subprocess.Popen([str(engine),'setup','--home',str(home),'--bridge',str(bridge),'--no-browser'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            line=setup.stdout.readline()
            if not line:raise RuntimeError('Frozen setup failed: '+setup.stderr.read())
            url=json.loads(line)['setup_url'];parsed=urlsplit(url);base='http://'+parsed.netloc;token=parse_qs(parsed.query)['token'][0]
            assert 'Find my mail accounts' in urllib.request.urlopen(url,timeout=5).read().decode()
            def post(path,value):
                req=urllib.request.Request(base+path,data=json.dumps(value).encode(),headers={'Content-Type':'application/json','Origin':base,'X-Setup-Token':token})
                return json.loads(urllib.request.urlopen(req,timeout=30).read())
            assert post('/api/inventory',{})['accounts'][0]['id']=='demo'
            result=post('/api/install',{'selected_ids':['demo'],'clients':['claude-code','codex'],'language':'English','time_zone':'Europe/Berlin','initial_days':3})
            assert result['initial_days']==3
            workspace=Path(result['workspace']);assert (workspace/'.mcp.json').is_file();assert (workspace/'.codex/agents/mail_thread_worker.toml').is_file()
            for directory in ('.claude/skills/mail-triage', '.agents/skills/mail-triage'):
                assert 'name: mail-triage' in (workspace/directory/'SKILL.md').read_text()
                assert (workspace/directory/'agents/openai.yaml').is_file()
            assert json.loads((workspace/'configuration.json').read_text())['initial_days']==3
            assert 'claude-artifacts-manifest' in (workspace/'assets/claude-app.html').read_text()
            state=json.loads((workspace/'setup-state.json').read_text());installed=Path(state['command']);assert installed.is_file() and str(installed).startswith(str(home))
            post('/api/quit',{});assert setup.wait(timeout=10)==0
            processes=[]
            try:
                def client(worker=False):
                    env={k:v for k,v in os.environ.items() if not k.startswith('MAIL_TRIAGE_') and k!='MAIL_BRIDGE_BIN'}
                    p=subprocess.Popen([str(installed),'mcp','--home',str(home)]+(['--worker'] if worker else []),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
                    processes.append(p);return p
                sequence=0
                def rpc(p,method,params):
                    nonlocal sequence
                    sequence+=1;p.stdin.write(json.dumps({'jsonrpc':'2.0','id':sequence,'method':method,'params':params})+'\n');p.stdin.flush()
                    line=p.stdout.readline()
                    if not line:raise RuntimeError('Frozen MCP failed: '+p.stderr.read())
                    return json.loads(line)
                def tool(p,name,values):
                    r=rpc(p,'tools/call',{'name':name,'arguments':values})
                    assert 'result' in r,r
                    value=r['result']['structuredContent'];assert value.get('ok',True),value;return value
                root=client();assert rpc(root,'initialize',{'protocolVersion':'2025-11-25'})['result']['serverInfo']['version']=='2.3.1'
                root_tools=rpc(root,'tools/list',{})['result']['tools'];assert len(root_tools)==28
                metadata={'id':'demo-source','account_id':'demo','account':'Demo University','mailbox':'INBOX','message_id':'demo@example.test','sender':'Sender <sender@example.test>','subject':'Demo thread','date_received':'2026-01-01T10:00:00Z','date_sent':'2026-01-01T10:00:00Z'}
                ingested=tool(root,'triage_ingest',{'messages':[metadata],'own_addresses':['me@example.test']})
                tid=ingested['results'][0]['thread_id']
                db=sqlite3.connect(workspace/'data/mail.db')
                db.execute("INSERT INTO runs(id,status,config_hash,started_at) VALUES('fixture-run','awaiting_analysis','fixture','2026-01-01T10:00:00Z')")
                db.execute("INSERT INTO run_threads(run_id,thread_id) VALUES('fixture-run',?)",(tid,));db.commit();db.close()
                batch=tool(root,'triage_work_prepare',{'run_id':'fixture-run'})
                claim=tool(root,'triage_work_claim',{'batch_id':batch['batch']['id'],'worker_id':'smoke','claim_key':'smoke'})
                worker=client(True);tools=rpc(worker,'tools/list',{})['result']['tools'];assert len(tools)==4
                denied=rpc(worker,'tools/call',{'name':'triage_sync','arguments':{}});assert 'error' in denied
                job=claim['job'];lease={'job_id':job['id'],'lease_token':job['lease_token']}
                context=tool(worker,'triage_work_context',{**lease,'refresh':False})
                analysis={'client_key':claim['analysis_key'],'expected_revision':context['revision'],'rules_version':context['rules_version'],'basis_message_ids':context['basis_message_ids'],'basis_note_ids':context['basis_note_ids'],'provider':'fixture','model':'no-real-model','prompt_version':'smoke','summary':'Metadata-only fixture; no real mail was read.','category':'Demo','priority':'normal','priority_reason':'Synthetic test','context_complete':False,'needs_review':True,'notes':'PRIVATE WORKING NOTES','decisions':['Fixture decision'],'open_questions':['Fixture question'],'reply_guidance':'Check the original mail.'}
                saved=tool(worker,'triage_work_complete',{**lease,'analysis':analysis});assert saved['job_state']=='review'
                status=tool(root,'triage_work_status',{'batch_id':batch['batch']['id']});assert status['finished'] and status['needs_attention']
                report=tool(root,'triage_report',{});page=Path(report['path']).read_text()
                assert report['thread_count']==1 and 'Metadata-only fixture' in page
                assert 'Incomplete context' in page and 'Needs review' in page
                assert not report['browser_opened']
                app_data_path=Path(report['app_data_path']);app_data=json.loads(app_data_path.read_text())
                assert app_data_path.stat().st_mode&0o777==0o600
                assert app_data['schema']=='mail-triage-app/1' and app_data['thread_count']==1
                assert app_data['threads'][0]['decisions']==['Fixture decision']
                assert app_data['threads'][0]['open_questions']==['Fixture question']
                assert app_data['threads'][0]['reply_guidance']=='Check the original mail.'
                assert 'PRIVATE WORKING NOTES' not in app_data_path.read_text()
                rendered=subprocess.run([str(installed),'report','--home',str(home),'--no-browser'],capture_output=True,text=True,check=True,env={k:v for k,v in os.environ.items() if not k.startswith('MAIL_TRIAGE_') and k!='MAIL_BRIDGE_BIN'})
                assert json.loads(rendered.stdout)['thread_count']==1
            finally:
                for p in processes:
                    if p.poll() is None:p.stdin.close();p.wait(timeout=10)
            print(json.dumps({'ok':True,'frozen_setup':True,'private_install_copy':True,'client_projects':['claude-code','codex'],'project_skills_installed':True,'configured_initial_days':3,'local_html_report':True,'report_entry_mode':True,'private_companion_json':True,'companion_template_installed':True,'root_tools':28,'worker_tools':4,'leased_analysis_saved':True,'review_flag_preserved':True,'real_mail_access':False}))
        finally:
            if setup.poll() is None:setup.terminate();setup.wait(timeout=10)


if __name__=='__main__':main()

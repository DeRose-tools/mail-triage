#!/usr/bin/env python3
"""Build a self-contained macOS setup app; no mail/account data is packaged."""
import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args, env=None):
    subprocess.run([str(a) for a in args], check=True, env=env)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bridge-source', required=True, help='Apple Bridges checkout containing mail-bridge.swift')
    parser.add_argument('--output', required=True)
    parser.add_argument('--arch', choices=['arm64','x86_64','universal2'], default=platform.machine())
    parser.add_argument('--sign', default='-', help='Developer ID identity, or - for local ad-hoc signing')
    args = parser.parse_args(argv)
    source = Path(args.bridge_source).resolve()/'mail-bridge.swift'
    if not source.is_file(): parser.error('mail-bridge.swift not found in bridge-source')
    output = Path(args.output).resolve(); output.mkdir(parents=True, exist_ok=True)
    app = output/'Mail Triage.app'
    if app.exists(): parser.error('Output app already exists; choose an empty output directory.')
    with tempfile.TemporaryDirectory(prefix='mail-triage-build-') as tmp:
        tmp = Path(tmp); cache = tmp/'swift-cache'
        arches = ['arm64','x86_64'] if args.arch == 'universal2' else [args.arch]
        for arch in arches:
            run(['swiftc','-O','-module-cache-path',cache,'-target',arch+'-apple-macosx14.0',source,'-o',tmp/('mail-bridge-'+arch)])
            run(['swiftc','-O','-module-cache-path',cache,'-target',arch+'-apple-macosx14.0',ROOT/'macos/Launcher.swift','-o',tmp/('launcher-'+arch)])
        contents = app/'Contents'; resources = contents/'Resources'
        (resources/'bin').mkdir(parents=True); (contents/'MacOS').mkdir()
        for base,target in [('mail-bridge',resources/'bin/mail-bridge'),('launcher',contents/'MacOS/MailTriage')]:
            if len(arches)>1: run(['lipo','-create',*[tmp/(base+'-'+a) for a in arches],'-output',target])
            else: shutil.copy2(tmp/(base+'-'+arches[0]),target)
        plist = {'CFBundleIdentifier':'org.mailtriage.desktop','CFBundleName':'Mail Triage','CFBundleDisplayName':'Mail Triage',
                 'CFBundleExecutable':'MailTriage','CFBundlePackageType':'APPL','CFBundleShortVersionString':'2.3.1','CFBundleVersion':'231',
                 'LSMinimumSystemVersion':'14.0','LSUIElement':True,'NSAppleEventsUsageDescription':'Mail Triage reads your selected Mail accounts to build conversation context. It never sends mail automatically.'}
        (contents/'Info.plist').write_bytes(plistlib.dumps(plist))
        run([sys.executable,'-m','PyInstaller','--noconfirm','--clean','--onedir','--name','mail-triage-engine',
             '--target-arch',args.arch,'--distpath',tmp/'dist','--workpath',tmp/'work','--specpath',tmp,
             '--paths',ROOT,'--add-data',str(ROOT/'mail_triage/schema.sql')+':mail_triage',
             '--add-data',str(ROOT/'assets/setup.html')+':assets',
             '--add-data',str(ROOT/'assets/report.html')+':assets',
             '--add-data',str(ROOT/'assets/report.js')+':assets',
             '--add-data',str(ROOT/'assets/claude-app.html')+':assets',
             '--add-data',str(ROOT/'skills/mail-triage')+':skills/mail-triage',ROOT/'triage_entry.py'], env={**os.environ,'PYINSTALLER_CONFIG_DIR':str(tmp/'pyinstaller-cache')})
        shutil.copytree(tmp/'dist/mail-triage-engine',resources/'engine')
        for original, destination in [('LICENSE','MAIL-TRIAGE-LICENSE.txt'),('NOTICE','MAIL-TRIAGE-NOTICE.txt')]:
            if not (ROOT/original).is_file(): raise RuntimeError('Mail Triage '+original+' is required for distribution.')
            shutil.copy2(ROOT/original,resources/destination)
        license_file = Path(sys.base_prefix)/('lib/python%d.%d/LICENSE.txt' % sys.version_info[:2])
        if license_file.is_file(): shutil.copy2(license_file,resources/'PYTHON-LICENSE.txt')
        bridge_license = source.parent/'LICENSE'
        if not bridge_license.is_file(): raise RuntimeError('Apple Bridges LICENSE is required for distribution.')
        shutil.copy2(bridge_license,resources/'APPLE-BRIDGES-LICENSE.txt')
        from importlib.metadata import distribution
        pyinstaller = distribution('pyinstaller')
        for item in pyinstaller.files or []:
            if item.name == 'COPYING.txt':
                shutil.copy2(pyinstaller.locate_file(item), resources/'PYINSTALLER-LICENSE.txt'); break
        for name,path in [('mail-bridge',resources/'bin/mail-bridge'),('launcher',contents/'MacOS/MailTriage')]:
            run(['codesign','--force','--sign',args.sign,'--identifier','org.mailtriage.'+name,path])
        run(['codesign','--force','--deep','--sign',args.sign,app])
        run(['codesign','--verify','--deep','--strict',app])
    archive = output/('Mail-Triage-2.3.1-macOS-'+args.arch+'.zip')
    run(['ditto','-c','-k','--sequesterRsrc','--keepParent',app,archive])
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    skill_archive = output/'Mail-Triage-Skill-2.3.1.zip'
    with zipfile.ZipFile(skill_archive, 'w', compression=zipfile.ZIP_DEFLATED) as package:
        for name in ('SKILL.md', 'agents/openai.yaml'):
            package.write(ROOT/'skills/mail-triage'/name, 'mail-triage/'+name)
        for name in ('LICENSE', 'NOTICE'):
            package.write(ROOT/name, 'mail-triage/'+name)
    companion_archive = output/'Mail-Triage-Claude-App-2.3.1.zip'
    companion_guide = ('OPTIONAL CLAUDE COMPANION\n\n'
        'This HTML template contains no email data. Publish claude-app.html as a Claude artifact with desktop and sample capabilities, only when you choose to.\n'
        'In Claude Desktop, use Install as app. Installation, login and permissions are manual. Full access is a broad computer permission, not a file-scoped sandbox.\n'
        'Run Mail Triage setup from this release first, then generate a report to create the private mail-triage.json file in Workspace/data/reports.\n'
        'The installed companion reads that file, refreshes when it changes, and saves checklist ticks in mail-triage-app-state.json. Ticks do not change the archive.\n'
        'The same template is copied to Workspace/assets/claude-app.html by setup. It can also open a report JSON through a file picker in a normal browser.\n'
        'The generic local HTML report remains available through Mail Triage.app > Open report and works without installing this companion.\n'
        'The real installed Claude runtime has not been tested; regression tests use a simulated desktop API. No model or mail data is bundled.\n')
    with zipfile.ZipFile(companion_archive, 'w', compression=zipfile.ZIP_DEFLATED) as package:
        package.write(ROOT/'assets/claude-app.html', 'claude-app.html')
        for name in ('LICENSE', 'NOTICE'):
            package.write(ROOT/name, name)
        package.writestr('READ-ME-FIRST.txt', companion_guide)
    companion_digest = hashlib.sha256(companion_archive.read_bytes()).hexdigest()
    skill_digest = hashlib.sha256(skill_archive.read_bytes()).hexdigest()
    (output/'SHA256SUMS.txt').write_text(digest+'  '+archive.name+'\n'+skill_digest+'  '+skill_archive.name+'\n'+companion_digest+'  '+companion_archive.name+'\n')
    (output/'READ-ME-FIRST.txt').write_text('MAIL TRIAGE 2.3.1\n\n1. Extract the ZIP and open Mail Triage.app.\n2. If macOS blocks this local, non-notarized build, review it and use System Settings > Privacy & Security > Open Anyway.\n3. Find your accounts, select Claude Code and/or Codex, then create the workspace.\n4. Open a LOCAL project in your signed-in client and approve project trust/MCP once.\n5. Use /mail-triage in Claude Code or $mail-triage in Codex, or the start request shown by setup.\n\nThe app installs itself under ~/Applications and keeps private data in ~/Library/Application Support/MailTriage/Workspace.\nRuntime and Mail bridge are included; Python, Xcode and Git are not needed on the recipient Mac.\nThis build is '+args.arch+' for macOS 14+. It is '+('ad-hoc signed, not notarized. A trusted public release requires Developer ID signing and notarization.' if args.sign=='-' else 'signed; notarization must be performed separately before a public release.')+'\nAfter setup, reopen Mail Triage.app and choose Open report for the local HTML dashboard of saved summaries/actions. Reopen it after analysis to regenerate it. This does not read new mail or upload anything.\nThe optional Claude companion template is included at Workspace/assets/claude-app.html and as a separate release ZIP. Publishing/installing that artifact requires your action; generating a report now also creates the private JSON it reads.\nNo email/configuration/database from the build machine is included.\nNo mail is analyzed until requested in your AI client. No automatic sending, deletion, scheduling or publication.\n')
    print(json.dumps({'app':str(app),'archive':str(archive),'sha256':digest,'skill_archive':str(skill_archive),'skill_sha256':skill_digest,'companion_archive':str(companion_archive),'companion_sha256':companion_digest,'architecture':args.arch}))


if __name__ == '__main__': main()

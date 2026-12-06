#!/usr/bin/env python3
"""Run all repository suites plus upgrade regressions; preserve failure evidence."""
import argparse
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--portable',action='store_true',help='Use the existing CI mode for a development clone; machine wiring is checked in the live vault.')
    args=parser.parse_args()
    env=dict(os.environ,LANG='en_US.UTF-8',LC_ALL='en_US.UTF-8')
    if args.portable:
        env['CI']='true'
    out=ROOT/'reports/upgrade-checks'/time.strftime('%Y%m%dT%H%M%S')
    out.mkdir(parents=True,exist_ok=True)
    suites=['phase0_check.rb','phase1_check.rb','phase1_5_check.rb','phase2_5_check.rb','phase1_5_secrets_check.rb','phase2_safety_check.rb','phase3_check.rb']
    commands=[('ruby-'+s,['ruby','scripts/'+s]) for s in suites]
    commands.append(('upgrade-regressions',[sys.executable,'-m','unittest','discover','-s','tests','-v']))
    tracked=subprocess.check_output(['git','ls-files','-z'],cwd=ROOT).decode().split('\0')
    code=[p for p in tracked if p.endswith('.py')]+['bin/agent-memory-mcp','bin/agent-memory-cli']
    for path in code:
        ast.parse((ROOT/path).read_text(encoding="utf-8"),filename=path)
    commands.append(('secret-scan',[sys.executable,'scripts/secret_scan.py','--quiet']+[p for p in tracked if p]))
    results=[]
    for name,command in commands:
        p=subprocess.run(command,cwd=ROOT,env=env,capture_output=True,text=True, encoding="utf-8")
        (out/(name+'.log')).write_text(p.stdout+p.stderr, encoding="utf-8")
        results.append({'name':name,'exit_code':p.returncode})
        print(('PASS ' if p.returncode==0 else 'FAIL ')+name,flush=True)
    report={'portable':args.portable,'checks':results,'passed':all(r['exit_code']==0 for r in results)}
    (out/'result.json').write_text(json.dumps(report,indent=2), encoding="utf-8")
    print('Report: '+str(out))
    return 0 if report['passed'] else 1

if __name__=='__main__':
    raise SystemExit(main())

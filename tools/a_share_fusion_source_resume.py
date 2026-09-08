"""Bounded sequential reconnections for transient public provider failures."""
from datetime import datetime,timezone
from pathlib import Path
import subprocess
import sys
import time

from a_share_fusion_prepare import WORK,sha
from a_share_portfolio_io import atomic_write_json,read_json


def child():
    import baostock as bs
    from a_share_fusion_sources import recover_priority
    for name in ('query_dividend_data','query_history_k_data_plus'):
        original=getattr(bs,name)
        def paced(*args,_call=original,**kwargs):
            time.sleep(.3)
            return _call(*args,**kwargs)
        setattr(bs,name,paced)
    recover_priority()


def resume():
    run=WORK/'source-resumptions'/str(time.time_ns());run.mkdir(parents=True)
    atomic_write_json(run/'plan.json',{'max_attempts':10,'stop_after_no_progress_attempts':3,
        'pause_seconds_between_attempts':10,'minimum_request_pause_seconds':.3,
        'source_script_sha256':sha(Path(__file__).with_name('a_share_fusion_sources.py')),
        'runner_sha256':sha(__file__),'query_manifest_sha256':sha(WORK/'source-gap-recovery.json'),
        'credentials_sent':False,'queries_or_records_changed':False,
        'reason':'Observed repeated transient receive failures after successful progress. Fresh single connections, same provider and exact remaining queries; all failures retained.'})
    count=lambda:len(list((WORK/'dividends').glob('*.json.gz')))+len(list((WORK/'raw-bars').glob('*.json.gz')))
    no_progress=0
    for attempt in range(10):
        before=count()
        with (run/f'attempt-{attempt+1}.log').open('w') as log:
            result=subprocess.run([sys.executable,__file__,'child'],stdout=log,stderr=subprocess.STDOUT)
        after=count();no_progress=no_progress+1 if after==before else 0
        status={'attempt':attempt+1,'exit_code':result.returncode,'new_files':after-before,
            'no_progress_attempts':no_progress,'at':datetime.now(timezone.utc).isoformat()}
        atomic_write_json(run/f'attempt-{attempt+1}.json',status);print(status,flush=True)
        if read_json(WORK/'source-worker-current.json')['completed_symbols']==3354:return
        if no_progress>=3:return
        time.sleep(10)


if __name__=='__main__':child() if len(sys.argv)>1 and sys.argv[1]=='child' else resume()

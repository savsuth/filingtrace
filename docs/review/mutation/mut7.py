import subprocess, shutil, sys, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
# Mutants for the final hardening (2026-12-22): durable sync with F_FULLFSYNC and no silent
# downgrade (H-1), head-first appends with roll-forward (H-2), no followed links (H-3);
# and from the release-candidate review, a lock that cannot be asked is refused (R-1).
R=Path(sys.argv[1]); S=Path(sys.argv[2]); B=R/"backend"
C="src/weekly_intel/collect/campaign.py"; CH="src/weekly_intel/chained_log.py"; JO="src/weekly_intel/spike_a/journal.py"
DU="src/weekly_intel/durable.py"; DS="src/weekly_intel/document_store.py"; RU="src/weekly_intel/spike_a/runner.py"
M=[
("macOS gets plain fsync",DU,'FULL_SYNC: int | None = getattr(fcntl, "F_FULLFSYNC", None) if sys.platform == "darwin" else None','FULL_SYNC: int | None = None'),
("a refused full flush is ignored",DU,"        fcntl.fcntl(descriptor, FULL_SYNC)\n","        try:\n            fcntl.fcntl(descriptor, FULL_SYNC)\n        except OSError:\n            pass\n"),
("a failed sync is ignored",CH,"            view = view[os.write(descriptor, view) :]\n        sync(descriptor)\n","            view = view[os.write(descriptor, view) :]\n        try:\n            sync(descriptor)\n        except OSError:\n            pass\n"),
("symbolic links followed",CH,"os.O_WRONLY | os.O_NOFOLLOW | flags","os.O_WRONLY | flags"),
("head rename not made durable",CH,"    fresh.replace(head)\n    sync_directory(head.parent)\n","    fresh.replace(head)\n"),
("log written before the head",CH,"    write_head(head, event, mode)\n    if held is not None:\n        held()\n    write_synced(log, event.line(), APPEND, mode)","    write_synced(log, event.line(), APPEND, mode)\n    write_head(head, event, mode)\n    if held is not None:\n        held()"),
("no ownership check between head and log",CH,"    if held is not None:\n        held()\n",""),
("a head behind the log accepted",CH,"    if events and seq == len(events) and events[-1].hash == value:","    if events and 1 <= seq <= len(events) and events[seq - 1].hash == value:"),
("the head's event trusted without its hash",CH,"if (ahead.seq, ahead.prev, ahead.hash) == (seq, prev, value) and ahead.hash == digest(","if (ahead.seq, ahead.prev, ahead.hash) == (seq, prev, value) or ahead.hash == digest("),
("the head's event trusted without its chain",CH,"if (ahead.seq, ahead.prev, ahead.hash) == (seq, prev, value) and ahead.hash == digest(","if (ahead.seq, ahead.hash) == (seq, value) and ahead.hash == digest("),
("a missing log not read from the head",CH,'        if head.exists():\n            return b""\n',""),
("journal does not roll forward",JO,'        if complete.count(b"\\n") < len(events):  # the head\'s event, rolled forward','        if False:  # the head\'s event, rolled forward'),
("journal rolls forward without its run lock",JO,"            journal.check_owner()\n            journal._broken = True","            journal._broken = True"),
("ledger rolls forward in memory only",C,"                write_synced(path, ahead.line(), APPEND, FILE_MODE)\n",""),
("ledger rolls forward under a lost lock",C,"            if ahead is not None:  # the head's event, rolled forward into the log\n                _still_held(self._held)\n","            if ahead is not None:  # the head's event, rolled forward into the log\n"),
("a ledger whose first event is in the head refused",C,"            if not (directory / HEAD).exists():  # else its first event is in the head","            if True:"),
("an unverifiable ledger lock trusted",C,"    if not callable(check):\n        raise LedgerRefusalError(\"ledger_lock_lost\", \"the shared ledger lock cannot be verified\")","    if not callable(check):\n        return"),
("an unverifiable run lock trusted",RU,"    if not callable(check):\n        raise RunRefusedError(\"the run lock cannot be verified with its server\")","    if not callable(check):\n        return None"),
("documents synced outside durable",DS,"                sync(handle.fileno())","                os.fsync(handle.fileno())"),
]
T=["tests/unit/test_durable_writes.py","tests/unit/test_torn_line_crashes.py","tests/unit/test_sec_hardening.py","tests/unit/test_sec_ledger.py","tests/unit/test_spike_a_journal.py","tests/unit/test_document_store.py","tests/unit/test_real_execution.py"]
bad=0
for n,f,a,b in M:
    c=(B/f).read_text().count(a)
    if c!=1: print("BAD",n,c); bad+=1
if bad: sys.exit(1)
def one(i):
    n,f,a,b=M[i]; d=S/"work-mut7"/str(i); shutil.rmtree(d,ignore_errors=True); d.mkdir(parents=True)
    for x in ("src","tests"): shutil.copytree(B/x,d/"backend"/x,ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(B/"pyproject.toml",d/"backend"); shutil.copy(B/"Dockerfile",d/"backend"); [shutil.copytree(R/x,d/x) for x in ("config","deploy","docs")]
    p=d/"backend"/f; s=p.read_text(); p.write_text(s.replace(a,b))
    try: r=subprocess.run([B/".venv/bin/python","-m","pytest","-q","-x","-p","no:cacheprovider","-p","no:randomly","-m","not db",*T],cwd=d/"backend",capture_output=True,text=True,timeout=300,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"}); rc=r.returncode; out=r.stdout
    except subprocess.TimeoutExpired: rc=124; out="TIMEOUT"
    last=[l for l in out.splitlines() if l.startswith(("FAILED","ERROR"))][:1] or out.splitlines()[-1:]
    shutil.rmtree(d,ignore_errors=True)
    return f"{'killed  ' if rc==1 else 'SURVIVED' if rc==0 else ('TIMEOUT ' if rc==124 else 'ERR'+str(rc))} {n}: {last[0].replace('tests/unit/','')[:105] if last else ''}"
M.append(("CONTROL (no mutation)",M[0][1],"",""))
control=one(len(M)-1); M.pop()
print(control)
if not control.startswith("SURVIVED"): print("INVALID HARNESS: the unmodified copy fails"); sys.exit(2)
only=[int(x) for x in sys.argv[3:]] or range(len(M))
with ThreadPoolExecutor(4) as ex: rows=list(ex.map(one,only))
print("\n".join(rows))
k=sum(r.startswith("killed") for r in rows); s_=sum(r.startswith("SURVIVED") for r in rows); t=sum(r.startswith("TIMEOUT") for r in rows)
print(f"attempted {len(rows)}, caught {k}, survived {s_}, timed out {t}, invalid {len(rows)-k-s_-t}")

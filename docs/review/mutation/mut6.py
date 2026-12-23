import subprocess, shutil, sys, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
# Mutants for the final integrity investigation (2026-12-22): ledger lock ownership at every
# write (L-1), crash-safe and repeatable recovery of an unfinished last line (L-2, L-3).
R=Path(sys.argv[1]); S=Path(sys.argv[2]); B=R/"backend"
C="src/weekly_intel/collect/campaign.py"; CH="src/weekly_intel/chained_log.py"; JO="src/weekly_intel/spike_a/journal.py"
M=[
# chained_log: set_aside and unrecorded
("copy not made durable before the cut",CH,"    sync_directory(path.parent)  # the copy exists, durably, before the original is cut\n",""),
("cut without comparing the size",CH,"if size != keep + len(tail) or os.pread(descriptor, len(tail), keep) != tail:","if os.pread(descriptor, len(tail), keep) != tail:"),
("cut without comparing the bytes",CH,"if size != keep + len(tail) or os.pread(descriptor, len(tail), keep) != tail:","if size != keep + len(tail):"),
("cut unconditionally",CH,"if size != keep + len(tail) or os.pread(descriptor, len(tail), keep) != tail:","if False:"),
("copy appended to, not replaced",CH,"    write_synced(kept, tail, REPLACE, mode)","    write_synced(kept, tail, APPEND, mode)"),
("unrecorded copies never found",CH,"if name in recorded or not (match := pattern.fullmatch(name)):","if True:"),
("recorded copies found again",CH,"if name in recorded or not (match := pattern.fullmatch(name)):","if not (match := pattern.fullmatch(name)):"),
("a copy that does not match its name accepted",CH,"if not digest.startswith(match.group(1)):","if False:"),
# campaign: the shared lock at every write
("no lock check before an append",C,"        _still_held(self._held)\n        try:\n            append(","        try:\n            append("),
("no lock check before the operation returns",C,"                _still_held(held)  # before anyone acts on what was read or written\n",""),
("no lock check before a repair",C,"                _still_held(self._held)\n                set_aside(","                set_aside("),
("no lock check before creating",C,"                _still_held(held)\n                append(","                append("),
("no lock check after creating",C,"                    held=lambda: _still_held(held),\n                )\n                _still_held(held)\n","                    held=lambda: _still_held(held),\n                )\n"),
("a lost lock is never noticed",C,"    if held is None:\n        return\n    check = getattr(held, \"assert_held\", None)","    return\n    check = getattr(held, \"assert_held\", None)"),
("ledger forgets what it set aside",C,"        self.torn_files.add(str(data[\"file\"]))","        str(data[\"file\"])"),
("ledger records no copy a crash left",C,"kept = unrecorded(path, state.torn_files)","kept = []"),
# journal
("journal forgets what it set aside",JO,"        self.torn_files.add(str(data[\"file\"]))","        str(data[\"file\"])"),
("journal records no copy a crash left",JO,"for name, digest in unrecorded(path, journal.record.torn_files):","for name, digest in []:"),
("journal repairs without its run lock",JO,"            journal.check_owner()\n            set_aside(","            set_aside("),
]
T=["tests/unit/test_torn_line_crashes.py","tests/unit/test_sec_hardening.py","tests/unit/test_sec_ledger.py","tests/unit/test_spike_a_journal.py","tests/unit/test_real_execution.py"]
bad=0
for n,f,a,b in M:
    c=(B/f).read_text().count(a)
    if c!=1: print("BAD",n,c); bad+=1
if bad: sys.exit(1)
def one(i):
    n,f,a,b=M[i]; d=S/"work-mut6"/str(i); shutil.rmtree(d,ignore_errors=True); d.mkdir(parents=True)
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

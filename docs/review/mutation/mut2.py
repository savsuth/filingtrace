import subprocess, shutil, sys, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
R=Path(sys.argv[1]); S=Path(sys.argv[2]); B=R/"backend"; P="src/weekly_intel/spike_a/"
F,RU,J,PL,SC,ST,V,W,RE,CL,MO=(P+x+".py" for x in ("fetch","runner","journal","plan","scope","stops","validate","walk","report","cli","mock_sec"))
M=[
("budget check off",F,"if used >= self._scope.max_requests:","if False:"),
("budget off by one",F,"if used >= self._scope.max_requests:","if used > self._scope.max_requests:"),
("plan-ahead budget check off",RU,"if pending > allowed:","if False:"),
("attempt journaled after sending",F,'''        self._journal.append("attempt", n=n, request=planned.id, url=str(request.url))
        try:
            response = self._inner.handle_request(request)''','''        try:
            response = self._inner.handle_request(request)
            self._journal.append("attempt", n=n, request=planned.id, url=str(request.url))'''),
("403 does not latch",F,'''            self.stop(StopExecution("http_403", detail))''','''            pass'''),
("latched stop ignored",F,'''        if self.stopped is not None:
            raise self.stopped
''',''),
("403 treated as failure",F,'''                    raise StopExecution("http_403", request.id)  # the transport's detail wins''','''                    return self._failed(request, "http_403")'''),
("403 resumable",ST,'{"disk_space",','{"http_403", "disk_space",'),
("403 after crash resumable",J,"if 403 in self.statuses:","if False:"),
("wire size limit off",F,"if total > self._scope.max_file_bytes:","if False:"),
("decoded size limit off",F,"if size > self._scope.max_file_bytes:","if False:"),
("declared size check off",F,"if length is not None and length > self._scope.max_file_bytes:","if False:"),
("size stop resumable",ST,'{"disk_space",','{"file_too_large", "disk_space",'),
("length mismatch accepted",F,"if length is not None and response.num_bytes_downloaded != length:","if False:"),
("empty body accepted",F,"if size == 0:","if False:"),
("disk preflight off",RU,"if free < scope.min_free_bytes:","if False:"),
("disk checkpoint off",F,"if free < self._scope.min_free_bytes:","if False:"),
("disk check inside body off",F,"if unchecked >= DISK_CHECK_EVERY:","if False:"),
("scope of URL unchecked",F,'or not self._permitted(request.url):',':'),
("redirect may change path",F,"and url.raw_path == planned.raw_path",""),
("userinfo allowed",F,"and not url.userinfo",""),
("scope check off",RU,"    check_scope(scope)\n    _check_root(sec, root)\n","    _check_root(sec, root)\n"),
("recorded scope unchecked",RU,"return check_scope(Scope(companies=companies, **raw))","return Scope(companies=companies, **raw)"),
("scope fingerprint unchecked",RU,'if scope.fingerprint != header.get("scope_fingerprint"):',"if False:"),
("corpus fingerprint unchecked",RU,'if sec.fingerprint != header.get("source_fingerprint"):',"if False:"),
("runner version unchecked",RU,'or header.get("runner_version") != RUNNER_VERSION',""),
("mode unchecked",RU,'if header.get("mode") != sec.mode or header','if header'),
("identity unchecked in preflight",RU,"parsed = SecIdentity.parse(identity)","parsed = SecIdentity(identity or 'x y@z.test')"),
("identity kept in 403 page",F,"kept, removed = _without_identity(body, self._identity)","kept, removed = body, False"),
("cut identity kept",F,"        if not complete:  # the cut may fall inside the identity\n            kept = kept[: -len(self._identity)]\n",""),
("validation off",F,"self._validate(request, self._store.read(stored.sha256))","pass"),
("stored hash not verified on reuse",RU,"self._store.verify(outcome.sha256, byte_size=outcome.byte_size)","self._store.path_for(outcome.sha256)"),
("changed filing accepted",RU,"if lost and request.accession and new","if False and new"),
("plan divergence ignored",RU,"if self._record.phases[phase] != planned:","if False:"),
("chain hash unchecked","src/weekly_intel/chained_log.py","and event.hash == digest(","and (event.hash or True) or digest("),
("chain order unchecked","src/weekly_intel/chained_log.py","valid = (event.seq, event.prev) == (seq, prev) and","valid ="),
("head unchecked",J,"    if (ahead := check_head(run_dir / HEAD, events)) is not None:\n        events.append(ahead)\n",""),
("broken journal keeps writing",J,"        if self._broken:","        if False:"),
("resume of ended run",RU,"        if not record.resumable:","        if False:"),
("no run lock",J,"fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)","pass"),
("temp files not removed",RU,"if removed := store.remove_own_temporary_files():","if removed := []:"),
("failures do not stop",RU,"if self._failures >= MAX_CONSECUTIVE_FAILURES:","if False:"),
("429 exhausted goes on",F,'raise StopExecution("rate_limited", f"{request.id} still 429 after retries")','return self._failed(request, "http_429")'),
("206 accepted",F,"if status != 200:","if status not in (200, 206):"),
("real without authorization",CL,"if args.mock or args.authorization is None:","if False:"),
("mock store guard off",CL,"if root == documents or documents in root.parents or root in documents.parents:","if False:"),
("ambiguous instance guessed",PL,'inline[0] if len(inline) == 1 else None','inline[0]'),
("failed run called completed",RU,"        if failed:\n","        if False:\n"),
("gateway refusal retried",F,"raise self.stop(_stop_for(exc)) from None",'raise httpx2.ConnectError("x") from None'),
]
T=["tests/unit/test_spike_a_runner.py","tests/unit/test_spike_a_journal.py","tests/unit/test_spike_a_plan.py","tests/unit/test_spike_a_cli.py"]
for n,f,a,b in M:
    c=(B/f).read_text().count(a)
    if c!=1: print("BAD",n,c)
def one(i):
    n,f,a,b=M[i]; d=S/"mut2b"/str(i); shutil.rmtree(d,ignore_errors=True); d.mkdir(parents=True)
    for x in ("src","tests"): shutil.copytree(B/x,d/"backend"/x,ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(B/"pyproject.toml",d/"backend"); shutil.copy(B/"Dockerfile",d/"backend"); [shutil.copytree(R/x,d/x) for x in ("config","deploy","docs")]
    p=d/"backend"/f; s=p.read_text(); p.write_text(s.replace(a,b))
    try: r=subprocess.run([B/".venv/bin/python","-m","pytest","-q","-x","-p","no:cacheprovider","-p","no:randomly",*T],cwd=d/"backend",capture_output=True,text=True,timeout=300,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"}); rc=r.returncode; out=r.stdout
    except subprocess.TimeoutExpired: rc=124; out="TIMEOUT"
    last=[l for l in out.splitlines() if l.startswith(("FAILED","ERROR"))][:1] or out.splitlines()[-1:]
    shutil.rmtree(d,ignore_errors=True)
    return f"{'killed  ' if rc==1 else 'SURVIVED' if rc==0 else ('TIMEOUT ' if rc==124 else 'ERR'+str(rc))} {n}: {last[0].replace('tests/unit/test_spike_a_','')[:105] if last else ''}"
M.append(("CONTROL (no mutation)",M[0][1],"",""))
control=one(len(M)-1); M.pop()
print(control)
if not control.startswith("SURVIVED"): print("INVALID HARNESS: the unmodified copy fails"); sys.exit(2)
only=[int(x) for x in sys.argv[3:]] or range(len(M))
with ThreadPoolExecutor(5) as ex: rows=list(ex.map(one,only))
print("\n".join(rows)); print(sum(r.startswith("killed") for r in rows),"of",len(rows),"killed")

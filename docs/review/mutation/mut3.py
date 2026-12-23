import subprocess, shutil, sys, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
R=Path(sys.argv[1]); S=Path(sys.argv[2]); B=R/"backend"; P="src/weekly_intel/spike_a/"
F,RU,J,PL,SC,ST,V,W,RE,CL,MO=(P+x+".py" for x in ("fetch","runner","journal","plan","scope","stops","validate","walk","report","cli","mock_sec"))
A,O=(P+x+".py" for x in ("assess","observe"))
M=[
("pending treated as answered",A,'_ANSWERED = ("collected", "nothing_found")','_ANSWERED = ("collected", "nothing_found", "pending")'),
("partial called complete",A,'completion = "partial" if reasons else "complete"','completion = "complete"'),
("run state ignored in assessment",A,'general = [] if record.state == "completed" else','general = [] if True else'),
("O18 answered without the filing",O,'    elif target is None:\n        status, problems = "pending"','    elif target is None:\n        status, problems = "collected"'),
("filing's own words unchecked",O,"        if dei.get(name) != value\n","        if False\n"),
("52 weeks accepted",O,"if (weeks := year.weeks(year.start, year.end)) != 53:","if (weeks := 0):"),
("amendment accepted as target",PL,"filing.form == target.form\n        and","filing.form.startswith(target.form)\n        and"),
("any year accepted",PL,"and filing.report_date.year == target.fiscal_year",""),
("year-end window unchecked",PL,'and low <= f"{filing.report_date:%m%d}" <= high',""),
("ambiguous target guessed",PL,"    if len(matches) > 1:\n        return nothing(\"target_ambiguous\", \", \".join(f.accession for f in matches))\n    [found] = matches","    found = matches[0]"),
("filings after cutoff used",PL,"known = {f.accession: f for f in listed if f.filing_date < as_of}","known = {f.accession: f for f in listed}"),
("collected filings fetched again",PL,"and f.accession not in collected",""),
("list need not reach stage 1",W,"return reaches is not None and all(f.accession != reaches for f in filings)","return False"),
("schemas fetched too",W,"instance_only=True)","instance_only=False)"),
("future cutoff allowed",RU,"if as_of > host.now().date():","if False:"),
("earlier cutoff allowed",RU,"    if as_of <= cutoff:","    if False:"),
("unfinished stage 1 accepted",RU,'if record.state != "completed":\n        raise RunRefusedError(f"stage 1','if False:\n        raise RunRefusedError(f"stage 1'),
("supplement of a supplement",RU,'if record.header.get("role") != "primary" or record','if record'),
("link unchecked",RU,"if link is not None and link != current:","if False:"),
("stage 1 documents unverified",RU,"        if own:\n","        if False:\n"),
("duplicate allowed",RU,"elif _collected_everything(other):","elif False:"),
("unfinished duplicate allowed",RU,"            if other.resumable:\n","            if False:\n"),
("404 blocks a retry",RU,"return bool(listed) and listed == held","return bool(listed)"),
("already answered stage 1 accepted",RU,"if any(is_target(f.filing, O18_TARGET) for f in basis.company.filings):","if False:"),
("parent lock not taken",RU,"with _held(sec, parent.run_dir):  # so","if True:  # so"),
("stage 1 rows see stage 2",A,"known = assess(first.observations, first.record, scope)","known = assess([*first.observations, *second.observations], first.record, scope)"),
("corrections dropped",A,"if after[label] != periods","if False"),
("changed listing ignored",A,"now.get(filing.accession) == filing","True"),
("reproduction not compared",RE,"            == recorded\n        )","            == recorded or True\n        )"),
("changed summary shown",RE,'if hashlib.sha256(data).hexdigest() != record.outputs["files"]["summary.json"]:',"if False:"),
("supplement ignores --real",CL,'    if mode == "real":\n        real, identity = _real(args)\n        if args.as_of is None:','    if False:\n        real, identity = _real(args)\n        if args.as_of is None:'),
]
T=["tests/unit/test_spike_a_stages.py","tests/unit/test_spike_a_cli.py"]
for n,f,a,b in M:
    c=(B/f).read_text().count(a)
    if c!=1: print("BAD",n,c)
def one(i):
    n,f,a,b=M[i]; d=S/"work-mut3"/str(i); shutil.rmtree(d,ignore_errors=True); d.mkdir(parents=True)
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
with ThreadPoolExecutor(3) as ex: rows=list(ex.map(one,only))
print("\n".join(rows)); print(sum(r.startswith("killed") for r in rows),"of",len(rows),"killed")

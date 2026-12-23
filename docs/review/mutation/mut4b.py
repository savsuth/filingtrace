import subprocess, shutil, sys, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
R=Path(sys.argv[1]); S=Path(sys.argv[2]); B=R/"backend"; P="src/weekly_intel/spike_a/"
F,RU,J,PL,SC,ST,V,W,RE,CL,MO=(P+x+".py" for x in ("fetch","runner","journal","plan","scope","stops","validate","walk","report","cli","mock_sec"))
A,O=(P+x+".py" for x in ("assess","observe"))
C,SE,H,AU="src/weekly_intel/collect/campaign.py","src/weekly_intel/collect/sec.py","src/weekly_intel/collect/http.py","src/weekly_intel/spike_a/authorization.py"
M=[
("reserve ignores the budget",C,"            if found.attempts >= found.limit:\n","            if False:\n"),
("replay ignores the limit",C,"if data[\"n\"] != campaign.attempts + 1 or campaign.attempts >= campaign.limit:","if False:"),
("limit not sticky",C,"campaign.limit = min(campaign.limit, limit)","campaign.limit = limit"),
("durable pause ignored",C,"return [hold for hold in (*self.pauses, *pending) if not self._superseded(hold)]","return [hold for hold in (*pending,) if not self._superseded(hold)]"),
("cross-process spacing ignored",C,"ready = max(wait, spacing)","ready = wait"),
("unknown outcome ignored",C,"            if p.holder != holder\n","            if False\n"),
("pause can be shortened",C,"return [hold for hold in (*self.pauses, *pending) if not self._superseded(hold)]","return [hold for hold in (*self.pauses[-1:], *pending) if not self._superseded(hold)]"),
("clock going back ignored",C,"if now < state.last_at - CLOCK_TOLERANCE:","if False:"),
("in-place change not noticed",C,"if not complete.startswith(self._raw):","if False:"),
("ledger head unchecked",C,"check_head(self.directory / HEAD, events, what=\"ledger\")","pass"),
("torn line kept",C,"if torn:  # a crash","if False:  # a crash"),
("revocation ignored when sending",C,"if entry.grant is None or entry.grant.id in state.revoked:","if entry.grant is None:"),
("expiry ignored when sending",C,"                if entry.grant.expires_at <= now:\n","                if False:\n"),
("second primary allowed",C,"if role == \"primary\" and found is not None:","if False:"),
("parent unchecked",C,"if found is None or parent != (found.primary_run, found.primary_anchor):","if found is None:"),
("authorization reuse allowed",C,"if known is not None and known != (grant.digest, campaign, run):","if False:"),
("network allowed without a grant",C,"        return live and entry.grant.id not in state.revoked","        return True"),
("open gateway without authorization",SE,"if not guard.network_allowed:","if False:"),
("open gateway with a test identity",SE,"        require_real_identity(identity)\n    lock = SecLock","    lock = SecLock"),
("default transport is the network",SE,"self._inner_factory = inner_factory or _no_network","self._inner_factory = inner_factory or _network_transport"),
("gate skips the ledger",SE,"            if guard is None:\n                break","            if True:\n                break"),
("pause not recorded durably",SE,"guard.answered(reservation, status=response.status_code, pause=pause)","guard.answered(reservation, status=response.status_code)"),
("ledger error hides the original",SE,"                except SecRefusalError:  # left unanswered","                except ZeroDivisionError:  # left unanswered"),
("acquire not bounded",SE,"connection, pid = _bounded(self._open, limit, _discard_pair, \"acquiring the SEC lock\")","connection, pid = self._open()"),
("other client reaches SEC",H,"if host == \"sec.gov\" or host.endswith(\".sec.gov\"):","if False:"),
("plan hash unchecked",AU,"if authorization.plan_hash != plan_hash(plan):","if False:"),
("terms unchecked",AU,"    if differ:\n","    if False:\n"),
("expired accepted",AU,"    if expires <= now:\n","    if False:\n"),
("future creation accepted",AU,"if created > now + CLOCK_SKEW:","if False:"),
("long validity accepted",AU,"if expires - created > MAX_VALIDITY:","if False:"),
("permission need not be true",AU,"if value is not True:","if not value:"),
("repeated field allowed",AU,"if len(keys) != len(set(keys)):","if False:"),
("shared file accepted",AU,"if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):","if False:"),
("link accepted",AU,"if not stat.S_ISREG(info.st_mode):","if False:"),
("mock plan authorizable",AU,"if plan[\"mode\"] != \"real\":","if False:"),
("mock takes an authorization",RU,"        if authorization is not None:\n            raise RunRefusedError(\"a mock run takes","        if False:\n            raise RunRefusedError(\"a mock run takes"),
("resume with a changed plan",RU,"if plan_hash(plan) != header.get(\"plan_hash\") or plan != header.get(\"plan\"):","if False:"),
("journal and ledger not reconciled",RU,"if not record.answered <= entry.attempts <= record.attempts:","if False:"),
("root mixes modes",RU,"if marker.read_text().strip() != mode:","if False:"),
("campaign not checked before creating",RU,"    if campaign in ledger.state.campaigns:\n","    if False:\n"),
("test identity for real",RU,"    if mode == \"real\":\n        require_real_identity(parsed)","    if False:\n        require_real_identity(parsed)"),
("real ledger created",RU,"        if sec.mode != \"mock\":\n            raise","        if False:\n            raise"),
("mode flags mixed",CL,"        return None if args.mock else \"real\"","        return \"real\""),
("authorization runs mock",CL,"    return \"mock\" if args.authorization is None else None","    return \"mock\""),
("refused attempts not marked",F,"error=exc.reason, refused=True","error=exc.reason"),
("ledger write failure not refused",C,"            if isinstance(exc, OSError):  # a refusal","            if False:  # a refusal"),
("parent link not in the plan",AU,"        \"parent\": parent,\n        \"target\": {","        \"parent\": None,\n        \"target\": {"),
]
T=["tests/unit/test_sec_hardening.py","tests/unit/test_sec_ledger.py","tests/unit/test_real_execution.py","tests/unit/test_sec_bypass.py","tests/unit/test_spike_a_cli.py","tests/unit/test_sec.py","tests/unit/test_http.py"]
for n,f,a,b in M:
    c=(B/f).read_text().count(a)
    if c!=1: print("BAD",n,c)
def one(i):
    n,f,a,b=M[i]; d=S/"work-mut4b"/str(i); shutil.rmtree(d,ignore_errors=True); d.mkdir(parents=True)
    for x in ("src","tests"): shutil.copytree(B/x,d/"backend"/x,ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(B/"pyproject.toml",d/"backend"); shutil.copy(B/"Dockerfile",d/"backend"); [shutil.copytree(R/x,d/x) for x in ("config","deploy","docs")]
    p=d/"backend"/f; s=p.read_text(); p.write_text(s.replace(a,b))
    try: r=subprocess.run([B/".venv/bin/python","-m","pytest","-q","-x","-p","no:cacheprovider","-p","no:randomly","-m","not db",*T],cwd=d/"backend",capture_output=True,text=True,timeout=300,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"}); rc=r.returncode; out=r.stdout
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

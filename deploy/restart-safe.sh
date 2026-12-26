#!/usr/bin/env bash
# Would a plain `docker compose up -d` keep the version that is running now?
#
#   deploy/restart-safe.sh          check only (exit 0 safe, 2 NOT safe, 1 could not tell)
#   deploy/restart-safe.sh --fix    write the running files into COMPOSE_FILE, prove it, restart nothing
#
# Why: releases were started with extra `-f` files that were never added to
# COMPOSE_FILE in .env. They ran fine, but any plain restart went back to an old
# image and dropped settings and mounted files (found 2026-12-26 in production).
# A release is not finished until this says SAFE. See deploy/README.md.
set -u
MODE=check; case "${1:-}" in "") ;; --fix) MODE=fix ;; *) echo "usage: $0 [--fix]"; exit 1 ;; esac
D=${DOGRAH_DIR:-/opt/dograh}; A=${DOGRAH_API:-dograh-api-1}
cd "$D" 2>/dev/null && [ -f .env ] || { echo "STOP: $D/.env not found."; exit 1; }
T=$(date +%Y%m%d-%H%M%S)
exec python3 - "$D" "$A" "${DOGRAH_BACKUPS:-/root}/voice-safe-$T" "$T" "$MODE" <<'P'
import json,os,re,shutil,subprocess,sys
D,A,K,T,FIX=sys.argv[1:]; FIX=FIX=="fix"
E={k:v for k,v in os.environ.items() if not k.startswith("COMPOSE_")}
def run(*a): return subprocess.run(a,capture_output=True,text=True,cwd=D,env=E,stdin=subprocess.DEVNULL)
def stop(m): print("STOP:",m,"The restart list (COMPOSE_FILE in .env) was not changed."); sys.exit(1)
P="com.docker.compose."
def insp(n): return json.loads(run("docker","inspect",n).stdout)[0]
a=insp(A)["Config"]["Labels"]; proj=a[P+"project"]; files=a[P+"project.config_files"].split(",")
if os.path.realpath(a[P+"project.working_dir"])!=os.path.realpath(D): stop("the voice system was started from another folder.")
gone=[f for f in files if not os.path.isfile(f)]
if gone: stop("these files are missing: "+", ".join(gone))
box={}
for n in run("docker","ps","--filter",f"label={P}project={proj}","--format","{{.Names}}").stdout.split():
    c=insp(n); l=c["Config"]["Labels"]
    if l.get(P+"oneoff")!="True": box[n]=(l[P+"service"],l[P+"config-hash"],c["Image"],c["Config"]["Image"])
def same(args):
    r=run("docker","compose",*args,"config","--hash","*")
    h=dict(x.split()[:2] for x in r.stdout.splitlines() if len(x.split())==2)
    j=run("docker","compose",*args,"config","--format","json")
    if r.returncode or j.returncode: return None,(r.stderr or j.stderr)[-300:]
    cfg=json.loads(j.stdout)
    if cfg.get("name")!=proj: return None,"project name differs"
    out={}
    for n,(s,hh,im,name) in box.items():
        w=cfg["services"].get(s,{}).get("image") or f"{proj}-{s}"
        i=run("docker","image","inspect","-f","{{.Id}}",w).stdout.strip()
        out[n]=h.get(s)==hh and i==im
    return out,""
before,e=same([])
if before is None: stop("could not read the current list: "+e)
print("  before: a normal restart would change",", ".join(sorted(n for n in before if not before[n])) or "nothing")
if all(before.values()): print(">>> RESULT: SAFE, a normal restart keeps the running version"); sys.exit(0)
if not FIX: print(">>> RESULT: NOT SAFE. Do not restart. The release is not finished: run this again with --fix"); sys.exit(2)
live=os.path.join(D,"live"); keep=[]
def make(f,i):
    if os.path.realpath(f).startswith(("/opt/",os.path.realpath(D)+"/")): return f
    t=os.path.join(live,f"{T}-{i:02d}-{os.path.basename(f)}"); os.makedirs(live,mode=0o700,exist_ok=True)
    shutil.copyfile(f,t); os.chmod(t,0o600); return t
if os.path.dirname(os.path.realpath(files[0]))!=os.path.realpath(D): stop("the first settings file is in another folder.")
want=[make(f,i) for i,f in enumerate(files)]
args=[x for f in want for x in ("-f",f)]
t,e=same(args)
if t is None: stop("the full list does not load: "+e)
if not t[A]: stop("even the full list does not match what is running. Send me this.")
worse=[n for n in t if before[n] and not t[n]]
if worse: stop("the full list would change "+", ".join(worse)+".")
os.makedirs(K,mode=0o700,exist_ok=True); shutil.copy2(".env",K+"/env")
L=[x for x in open(".env").read().splitlines() if not x.startswith("COMPOSE_FILE=")]+["COMPOSE_FILE="+":".join(want)]
tmp=".env.new"; open(tmp,"w").write("\n".join(L)+"\n"); shutil.copymode(".env",tmp); st=os.stat(".env"); os.chown(tmp,st.st_uid,st.st_gid); os.replace(tmp,".env")
after,e=same([])
if after is None or not after[A] or any(before[n] and not after[n] for n in after):
    shutil.copy2(K+"/env",".env"); stop("the check afterwards did not match, so I put the old list back.")
left=sorted(n for n in after if not after[n])
print("  after:  a normal restart would change",", ".join(left) or "nothing")
bad=sorted({m["Source"] for m in insp(A)["Mounts"] if m.get("Source","").startswith(("/root/","/tmp/"))})
if bad: print("  the running version still uses files in:",", ".join(bad))
print("  backup of .env:",K+"/env")
print(">>> RESULT:", "DONE, a normal restart now keeps the running version. Nothing was restarted." if not left else "the voice app is safe; the ones listed above still differ. Nothing was restarted.")
sys.exit(2 if left else 0)
P
